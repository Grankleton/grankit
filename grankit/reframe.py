"""Turn a landscape video into vertical/square by following the speaker's face."""
import urllib.request
from pathlib import Path

from . import config

_CASCADE_URL = "https://raw.githubusercontent.com/opencv/opencv/4.x/data/haarcascades/haarcascade_frontalface_default.xml"
_detector = None


def _get_detector():
    global _detector
    if _detector is not None:
        return _detector
    import cv2
    candidates = []
    if hasattr(cv2, "data"):
        candidates.append(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml")
    local = config.MODELS_DIR / "haarcascade_frontalface_default.xml"
    candidates.append(local)
    path = next((p for p in candidates if p.exists()), None)
    if path is None:
        try:
            urllib.request.urlretrieve(_CASCADE_URL, local)
            path = local
        except Exception:
            _detector = False
            return _detector
    det = cv2.CascadeClassifier(str(path))
    _detector = det if not det.empty() else False
    return _detector


def face_track(video, start, end, src_w, src_h, crop_w, step=0.5, log=None):
    """Return [(t_rel, x_left)] crop positions over the clip, smoothed into stable 'camera' shots."""
    center_x = (src_w - crop_w) / 2
    det = _get_detector()
    if not det:
        if log:
            log("Face detector unavailable, using center crop")
        return [(0.0, center_x)]
    import cv2
    cap = cv2.VideoCapture(str(video))
    samples = []
    t = start
    while t < end:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        scale = 480 / w
        small = cv2.resize(frame, (480, int(h * scale)))
        gray = cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
        faces = det.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(24, 24))
        if len(faces):
            fx, fy, fw, fh = max(faces, key=lambda f: f[2] * f[3])
            samples.append((t - start, (fx + fw / 2) / scale))
        else:
            samples.append((t - start, None))
        t += step
    cap.release()

    # fill gaps with last known face, then median smooth
    last = None
    filled = []
    for tt, x in samples:
        if x is not None:
            last = x
        filled.append((tt, last))
    first_known = next((x for _, x in filled if x is not None), None)
    if first_known is None:
        return [(0.0, center_x)]
    xs = [x if x is not None else first_known for _, x in filled]
    k = 2
    smooth = []
    for i in range(len(xs)):
        win = sorted(xs[max(0, i - k): i + k + 1])
        smooth.append(win[len(win) // 2])

    # quantize into shots: only move the "camera" when the face moves a lot
    thresh = crop_w * 0.18
    shots = []
    cur = smooth[0]
    for i, x in enumerate(smooth):
        if not shots:
            shots.append((filled[i][0], x))
            cur = x
        elif abs(x - cur) > thresh:
            # require it to persist for the next sample too
            nxt = smooth[i + 1] if i + 1 < len(smooth) else x
            if abs(nxt - cur) > thresh:
                shots.append((filled[i][0], x))
                cur = x
    result = []
    for tt, x in shots[:60]:
        left = min(max(0, x - crop_w / 2), src_w - crop_w)
        result.append((round(tt, 2), round(left)))
    return result


def crop_x_expr(shots):
    """Piecewise-constant ffmpeg expression for crop x."""
    if len(shots) == 1:
        return str(int(shots[0][1]))
    expr = str(int(shots[-1][1]))
    for i in range(len(shots) - 2, -1, -1):
        expr = f"if(lt(t\\,{shots[i + 1][0]})\\,{int(shots[i][1])}\\,{expr})"
    return expr


def build_video_filter(mode, src_w, src_h, out_w, out_h, shots=None):
    """mode: auto (face tracking crop) | center (center crop) | fit (whole frame on blurred background)."""
    target_ratio = out_w / out_h
    src_ratio = src_w / src_h
    if mode == "fit" or abs(src_ratio - target_ratio) < 0.01:
        if abs(src_ratio - target_ratio) < 0.01:
            return f"scale={out_w}:{out_h},setsar=1"
        return (f"split[a][b];[a]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
                f"crop={out_w}:{out_h},gblur=sigma=40,eq=brightness=-0.08[bg];"
                f"[b]scale={out_w}:{out_h}:force_original_aspect_ratio=decrease[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")
    if src_ratio > target_ratio:  # crop width
        crop_w = int(src_h * target_ratio) // 2 * 2
        crop_h = src_h // 2 * 2
        x = crop_x_expr(shots) if (mode == "auto" and shots) else str((src_w - crop_w) // 2)
        return f"crop={crop_w}:{crop_h}:{x}:0,scale={out_w}:{out_h},setsar=1"
    crop_w = src_w // 2 * 2
    crop_h = int(src_w / target_ratio) // 2 * 2
    return f"crop={crop_w}:{crop_h}:0:{(src_h - crop_h) // 2},scale={out_w}:{out_h},setsar=1"


_YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
              "face_detection_yunet_2023mar.onnx")
_yunet = None


def _get_yunet():
    """OpenCV's YuNet face detector (much more accurate than the Haar cascade), or False."""
    global _yunet
    if _yunet is not None:
        return _yunet
    import cv2
    path = config.MODELS_DIR / "face_detection_yunet_2023mar.onnx"
    try:
        if not path.exists():
            tmp = path.with_suffix(".part")
            urllib.request.urlretrieve(_YUNET_URL, tmp)
            tmp.replace(path)
        _yunet = cv2.FaceDetectorYN.create(str(path), "", (320, 320), 0.75, 0.3, 50)
    except Exception:
        _yunet = False
    return _yunet


def _detect_faces(frame):
    """[(x, y, w, h)] in frame pixels, best first."""
    import cv2
    h, w = frame.shape[:2]
    scale = 960 / w
    small = cv2.resize(frame, (960, int(h * scale)))
    yn = _get_yunet()
    if yn:
        yn.setInputSize((small.shape[1], small.shape[0]))
        _, found = yn.detect(small)
        if found is None:
            return []
        found = sorted(found, key=lambda f: -f[14] * f[2] * f[3])  # confidence x size
        return [tuple(v / scale for v in f[:4]) for f in found]
    det = _get_detector()
    if not det:
        return []
    gray = cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
    found = det.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(28, 28))
    return [tuple(v / scale for v in f) for f in sorted(found, key=lambda f: -f[2] * f[3])]


def find_facecam(video, start, end, src_w, src_h, aspect, log=None):
    """Where the streamer's face is, for the facecam layout.

    Returns None (no steady face found), {"full": True} (the camera fills the frame, e.g. just chatting),
    or {"x", "y", "w", "h"}: a crop around the face with the given width/height aspect, the face in
    its upper half (head and shoulders, so reactions read clearly).
    """
    if not (_get_yunet() or _get_detector()):
        return None
    import cv2
    cap = cv2.VideoCapture(str(video))
    dur = max(0.5, end - start)
    n = max(8, min(30, int(dur / 0.5)))
    faces, diffs, prev = [], [], None
    import numpy as np
    for i in range(n):
        cap.set(cv2.CAP_PROP_POS_MSEC, (start + dur * i / n) * 1000)
        ok, frame = cap.read()
        if not ok:
            continue
        small = cv2.cvtColor(cv2.resize(frame, (160, 90)), cv2.COLOR_BGR2GRAY).astype(np.float32)
        if prev is not None:
            diffs.append(float(np.mean(np.abs(small - prev))))
        prev = small
        found = _detect_faces(frame)
        if found:
            fx, fy, fw, fh = found[0]
            faces.append((fx + fw / 2, fy + fh / 2, fw))
    cap.release()
    if len(faces) < max(3, n * 0.25):
        if log:
            log(f"Facecam: no steady face found ({len(faces)}/{n} frames)")
        return None

    def med(v):
        v = sorted(v)
        return v[len(v) // 2]
    cx, cy = med([f[0] for f in faces]), med([f[1] for f in faces])
    # IRL: a moving camera changes the whole picture all the time and the face never stays put, unlike a
    # facecam box fixed in a corner of a game. Then follow the streamer full screen instead.
    still = sum(1 for f in faces if abs(f[0] - cx) < src_w * 0.03 and abs(f[1] - cy) < src_h * 0.03) / len(faces)
    if diffs and med(diffs) > 20 and still < 0.4:
        if log:
            log("Facecam: moving camera (IRL), following the streamer full screen")
        return {"full": True, "irl": True}
    near = [f for f in faces if abs(f[0] - cx) < src_w * 0.08 and abs(f[1] - cy) < src_h * 0.08]
    if len(near) < max(3, n * 0.25):  # faces all over the place: probably gameplay, not a facecam
        if log:
            log("Facecam: face position isn't steady")
        return None
    fw = med([f[2] for f in near])
    if fw > src_w * 0.13:
        if log:
            log("Facecam: the camera fills the frame; following the face full screen")
        return {"full": True}
    ch = min(src_h, fw * 3.2)
    cw = ch * aspect
    if cw > src_w:
        cw, ch = src_w, src_w / aspect
    x = min(max(0, cx - cw / 2), src_w - cw)
    y = min(max(0, cy - ch * 0.42), src_h - ch)
    box = {"x": int(x) // 2 * 2, "y": int(y) // 2 * 2, "w": int(cw) // 2 * 2, "h": int(ch) // 2 * 2}
    if log:
        log(f"Facecam: face found in {len(near)}/{n} frames, cropping {box['w']}x{box['h']} at "
            f"{box['x']},{box['y']}")
    return box


# --------------------------------------------------------------------------- IRL: follow the streamer
# OpenCV's SFace model turns a face into a fingerprint, so the streamer can be told apart from the
# people around them: the face that shows up in (nearly) every clip of the stream is the streamer.

_SFACE_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/"
              "face_recognition_sface_2021dec.onnx")
_sface = None
SAME_PERSON = 0.36  # SFace cosine similarity for "same person" (OpenCV's recommended threshold is 0.363)


def _get_sface():
    global _sface
    if _sface is not None:
        return _sface
    import cv2
    path = config.MODELS_DIR / "face_recognition_sface_2021dec.onnx"
    try:
        if not path.exists():
            tmp = path.with_suffix(".part")
            urllib.request.urlretrieve(_SFACE_URL, tmp)
            tmp.replace(path)
        _sface = cv2.FaceRecognizerSF.create(str(path), "")
    except Exception:
        _sface = False
    return _sface


def _faces_with_ids(frame):
    """[(x, y, w, h, feature or None)] in frame pixels, best first."""
    import cv2
    import numpy as np
    yn, sf = _get_yunet(), _get_sface()
    if not yn:
        return [(*f, None) for f in _detect_faces(frame)]
    h, w = frame.shape[:2]
    scale = 960 / w
    small = cv2.resize(frame, (960, int(h * scale)))
    yn.setInputSize((small.shape[1], small.shape[0]))
    _, found = yn.detect(small)
    if found is None:
        return []
    out = []
    for f in sorted(found, key=lambda f: -f[14] * f[2] * f[3]):
        feat = None
        if sf and f[2] >= 24:  # too small to recognise reliably
            try:
                feat = sf.feature(sf.alignCrop(small, f)).flatten()
                feat = feat / (np.linalg.norm(feat) or 1.0)
            except cv2.error:
                feat = None
        out.append((f[0] / scale, f[1] / scale, f[2] / scale, f[3] / scale, feat))
    return out


def _sample_faces(video, start, end, n):
    import cv2
    cap = cv2.VideoCapture(str(video))
    dur = max(0.5, end - start)
    rows = []
    for i in range(n):
        t = start + dur * (i + 0.5) / n
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if ok:
            rows.append((t - start, _faces_with_ids(frame)))
    cap.release()
    return rows


def streamer_ref(sections, log=None):
    """The streamer's face fingerprint from a few clips of the stream: [(video, start, end)] -> vector or None.

    Faces are grouped by person; the person seen in the most clips (then most often, then biggest) wins.
    """
    import numpy as np
    if not _get_sface():
        if log:
            log("Face recognition unavailable: following the biggest face instead")
        return None
    groups = []  # {sum, n, clips, size}
    for k, (video, s, e) in enumerate(sections):
        for _, faces in _sample_faces(video, s, e, 12):
            for x, y, w, h, feat in faces[:4]:
                if feat is None:
                    continue
                best = max(groups, key=lambda g: float(feat @ (g["sum"] / np.linalg.norm(g["sum"]))), default=None)
                if best is not None and float(feat @ (best["sum"] / np.linalg.norm(best["sum"]))) >= SAME_PERSON:
                    best["sum"] = best["sum"] + feat
                    best["n"] += 1
                    best["clips"].add(k)
                    best["size"] += w
                else:
                    groups.append({"sum": feat.copy(), "n": 1, "clips": {k}, "size": w})
    if not groups:
        return None
    g = max(groups, key=lambda g: (len(g["clips"]), g["n"], g["size"]))
    if g["n"] < 3:
        return None
    if log:
        log(f"Streamer's face identified (seen in {len(g['clips'])}/{len(sections)} clips, {g['n']} frames)")
    return g["sum"] / np.linalg.norm(g["sum"])


def _pick(faces, ref):
    """The streamer among the faces (by fingerprint), or the biggest face when there's no fingerprint."""
    if ref is None:
        return faces[0] if faces else None
    scored = [(float(f[4] @ ref), f) for f in faces if f[4] is not None]
    best = max(scored, key=lambda s: s[0], default=None)
    return best[1] if best and best[0] >= SAME_PERSON - 0.06 else None


def streamer_spot(video, start, end, ref, n=10):
    """Where the streamer's face usually is in a clip, as (x, y) fractions of the frame, or None."""
    rows = _sample_faces(video, start, end, n)
    pts = []
    W = H = None
    import cv2
    cap = cv2.VideoCapture(str(video))
    W, H = cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1, cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1
    cap.release()
    for _, faces in rows:
        f = _pick(faces, ref)
        if f is not None:
            pts.append(((f[0] + f[2] / 2) / W, (f[1] + f[3] / 2) / H))
    if len(pts) < 3:
        return None
    xs, ys = sorted(p[0] for p in pts), sorted(p[1] for p in pts)
    return xs[len(xs) // 2], ys[len(ys) // 2]


def scene_kind(spots):
    """"facecam" when the streamer sits in the same spot in most clips (a facecam box over a game or
    video), else "camera" (a room or studio camera: the streamer moves around and has company)."""
    spots = [s for s in spots if s]
    if len(spots) < 2:
        return "facecam"
    best = max(sum(1 for t in spots if abs(t[0] - s[0]) < 0.09 and abs(t[1] - s[1]) < 0.09) for s in spots)
    return "facecam" if best >= max(2, 0.6 * len(spots)) else "camera"


def streamer_presence(video, start, end, ref, n=14):
    """Share of the clip (0-1) where the streamer's face is on screen."""
    rows = _sample_faces(video, start, end, n)
    return sum(1 for _, faces in rows if _pick(faces, ref)) / max(1, len(rows))


def _scan_people(video, start, end, ref, fps=10):
    """Every face over the clip, grouped into people, with how much each one's mouth is moving.

    Returns (times, people): people[i] = {"streamer": bool, "obs": {sample: (cx, cy, fw, mouth)}}.
    mouth = movement of the mouth region relative to the rest of the face (talking, not head motion).
    """
    import cv2
    import numpy as np
    yn = _get_yunet()
    cap = cv2.VideoCapture(str(video))
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 30
    every = max(1, round(src_fps / fps))
    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
    people, times, k, n = [], [], 0, 0
    total = int((end - start) * src_fps)

    def patch(gray, x0, y0, x1, y1):
        x0, y0 = max(0, int(x0)), max(0, int(y0))
        x1, y1 = min(gray.shape[1], int(x1)), min(gray.shape[0], int(y1))
        if x1 - x0 < 6 or y1 - y0 < 4:
            return None
        q = cv2.resize(gray[y0:y1, x0:x1], (24, 16)).astype("float32")
        return (q - q.mean()) / (q.std() + 8)

    while n < total:
        ok = cap.grab()
        n += 1
        if not ok:
            break
        if (n - 1) % every:
            continue
        ok, frame = cap.retrieve()
        if not ok:
            break
        t = (n - 1) / src_fps
        times.append(t)
        h, w = frame.shape[:2]
        scale = 960 / w
        small = cv2.resize(frame, (960, int(h * scale)))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        found = None
        if yn:
            yn.setInputSize((small.shape[1], small.shape[0]))
            _, found = yn.detect(small)
        sf = _get_sface()
        for f in (found if found is not None else [])[:6]:
            fx, fy, fw, fh = f[:4]
            if fw < 14:
                continue
            feat = None
            if sf and fw >= 24:
                try:
                    feat = sf.feature(sf.alignCrop(small, f)).flatten()
                    feat = feat / (np.linalg.norm(feat) or 1.0)
                except cv2.error:
                    feat = None
            cx, cy = fx + fw / 2, fy + fh / 2
            # which person is this? the streamer if it matches their fingerprint; otherwise by face
            # fingerprint, else by position (small faces)
            best, best_s = None, 0.0
            if ref is not None and feat is not None and float(feat @ ref) >= SAME_PERSON - 0.06:
                best = next((i for i, pp in enumerate(people) if pp["streamer"]), None)
                if best is None:
                    people.append({"feat": None, "obs": {}, "last": None, "prev": None, "streamer": True})
                    best = len(people) - 1
            for i, pp in enumerate(people if best is None else []):
                if feat is not None and pp["feat"] is not None:
                    sim = float(feat @ (pp["feat"] / np.linalg.norm(pp["feat"])))
                    if sim >= SAME_PERSON - 0.04 and sim > best_s:
                        best, best_s = i, sim
                elif pp["last"] is not None and k - pp["last"][0] <= 5:
                    lx, ly, lw = pp["last"][1:]
                    if abs(cx - lx) < lw * 0.8 and abs(cy - ly) < lw * 0.8 and best is None:
                        best, best_s = i, 0.0
            if best is None:
                is_streamer = ref is not None and feat is not None and float(feat @ ref) >= SAME_PERSON - 0.06
                people.append({"feat": feat.copy() if feat is not None else None, "obs": {}, "last": None,
                               "prev": None, "streamer": is_streamer})
                best = len(people) - 1
            pp = people[best]
            if feat is not None:
                pp["feat"] = feat.copy() if pp["feat"] is None else pp["feat"] + feat
            # mouth region (from YuNet's mouth-corner and nose landmarks) and an eye region for reference
            mx0, mx1 = min(f[10], f[12]), max(f[10], f[12])
            mw, ny, my = mx1 - mx0, f[9], (f[11] + f[13]) / 2
            mouth_p = patch(gray, mx0 - 0.3 * mw, (ny + my) / 2, mx1 + 0.3 * mw, my + max(4, 1.2 * (my - ny)))
            eyes_p = patch(gray, f[4] - 0.2 * fw, f[5] - 0.15 * fh, f[6] + 0.2 * fw, f[7] + 0.15 * fh)
            motion = None
            if pp["prev"] is not None and pp["prev"][0] == k - 1 and mouth_p is not None and eyes_p is not None:
                _, pm, pe = pp["prev"]
                if pm is not None and pe is not None:
                    motion = max(0.0, float(np.abs(mouth_p - pm).mean()) - 0.8 * float(np.abs(eyes_p - pe).mean()))
            pp["prev"] = (k, mouth_p, eyes_p)
            pp["last"] = (k, cx, cy, fw)
            if k not in pp["obs"] or fw / scale > pp["obs"][k][2]:
                pp["obs"][k] = (cx / scale, cy / scale, fw / scale, motion)
        k += 1
    cap.release()
    people = [pp for pp in people if len(pp["obs"]) >= 3]  # drop one-off false detections
    if ref is None and people:  # no fingerprint: the person on screen most (then biggest) is the subject
        main = max(people, key=lambda pp: (len(pp["obs"]), sum(o[2] for o in pp["obs"].values())))
        main["streamer"] = True
    return times, people


def follow_streamer(video, start, end, src_w, src_h, aspect, ref=None, log=None, words=None, step=0.1):
    """A smooth "camera operator": a wide shot centred on the streamer that cuts to whoever is talking.

    aspect: output width/height. words: [{start, end}] in clip time (when someone is talking).
    Returns {"w", "h", "track": [(t, x, y)], "visible", "switches"} or None (no face found).
    """
    import numpy as np
    times, people = _scan_people(video, start, end, ref, fps=round(1 / step))
    n = len(times)
    if n < 4 or not people:
        return None
    main = next((pp for pp in people if pp["streamer"]), None)
    if main is None:
        return None
    seen = [o for o in main["obs"].values()]
    if len(seen) < 3:
        return None
    fw = sorted(o[2] for o in seen)[len(seen) // 2]
    # wide framing: the face takes about 15% of the frame width, so the people and place around the
    # streamer stay in shot. Never zoom in tighter than ~1.5x the source.
    ch = min(src_h, max(src_h * 0.66, fw / 0.15 / aspect))
    cw = ch * aspect
    if cw > src_w:
        cw, ch = src_w, src_w / aspect
    cw, ch = int(cw) // 2 * 2, int(ch) // 2 * 2

    # --- who is talking: when there is speech, the person whose mouth moves most (clearly more than
    # the current subject's) takes over. Decided in 0.6 s windows, with a hold so the camera never flips.
    talk = np.zeros(n, bool)
    for wd in words or []:
        a, b = int(wd["start"] / step), int(wd["end"] / step) + 1
        talk[max(0, a):min(n, b)] = True
    win = 6
    subject = [None] * n
    near = [pp is main or (len(pp["obs"]) >= 5 and sorted(o[2] for o in pp["obs"].values())[len(pp["obs"]) // 2] >= fw * 0.5)
            for pp in people]
    # cuts happen where the new speaker *started* talking (decisions are backdated), and never sooner
    # than 1.5 s after the last cut
    events, cur, last_cut = [(0, main)], main, 0
    lead, lead_who, lead_from, quiet_from = 0, None, 0, None
    for w0 in range(0, n, win):
        idx = range(w0, min(n, w0 + win))
        scores = {}
        if talk[list(idx)].mean() >= 0.5:
            for pi, pp in enumerate(people):
                m = [pp["obs"][i][3] for i in idx if i in pp["obs"] and pp["obs"][i][3] is not None]
                if len(m) >= 3 and near[pi]:
                    scores[pi] = float(np.mean(m))
        top = max(scores, key=scores.get, default=None)
        cur_i = next(i for i, pp in enumerate(people) if pp is cur)
        if top is not None and people[top] is not cur and scores[top] > max(0.12, 1.6 * scores.get(cur_i, 0.0)):
            if lead_who == top:
                lead += 1
            else:
                lead, lead_who, lead_from = 1, top, w0
        else:
            lead, lead_who = 0, None
        if lead >= 2 and (lead_from - last_cut) * step >= 1.5:  # someone else has clearly been talking
            cur = people[lead_who]
            events.append((lead_from, cur))
            last_cut, lead, lead_who, quiet_from = lead_from, 0, None, None
            continue
        if cur is not main:  # they've stopped talking for ~1.2 s: back to the streamer
            quiet = scores.get(cur_i, 0.0) < 0.08
            quiet_from = (w0 if quiet_from is None else quiet_from) if quiet else None
            if quiet_from is not None and (w0 + win - quiet_from) * step >= 1.2 and (quiet_from - last_cut) * step >= 1.5:
                cur = main
                events.append((quiet_from, main))
                last_cut, quiet_from = quiet_from, None
    subject = [None] * n
    for (i0, who), nxt in zip(events, events[1:] + [(n, None)]):
        for i in range(i0, nxt[0]):
            subject[i] = who

    # --- where the camera wants to be: on the speaker, or both people when they fit in one shot
    targets, last_t = [], None
    for i in range(n):
        sub = subject[i]
        o = sub["obs"].get(i) or main["obs"].get(i)
        if o is None:
            targets.append(last_t)
            continue
        x, y = o[0], o[1] + ch * 0.08
        # the other person in the conversation (the streamer, or whoever is biggest next to them):
        # if both fit in one shot, with room around each, frame them together
        partner = main if sub is not main else max(
            (pp for pp, nr in zip(people, near) if nr and pp is not main and i in pp["obs"]),
            key=lambda pp: pp["obs"][i][2], default=None)
        if partner is not None and partner is not sub and i in partner["obs"]:
            q = partner["obs"][i]
            left, right = min(o[0] - 1.3 * o[2], q[0] - 1.3 * q[2]), max(o[0] + 1.3 * o[2], q[0] + 1.3 * q[2])
            if right - left <= cw:
                x = (left + right) / 2
        last_t = (x, y)
        targets.append(last_t)
    first = next((t for t in targets if t), None)
    if first is None:
        return None
    targets = [t or first for t in targets]
    # a cut wherever the speaker changes and the shot has to move: the camera jumps straight there
    cut_at = {i for i in range(1, n) if subject[i] is not subject[i - 1]
              and abs(targets[i][0] - targets[i - 1][0]) > cw * 0.15}
    seg_end, nxt = [n] * n, n
    for i in range(n - 1, -1, -1):
        seg_end[i] = nxt
        if i in cut_at:
            nxt = i

    # --- a smooth operator within each shot: ignore small wobbles (dead zone), look a little ahead
    # (never past the next cut), move with a critically damped spring, and always keep the speaker's
    # head and shoulders completely in frame
    look = 3
    goal_x, goal_y = targets[min(seg_end[0] - 1, look)]  # start already framed, not sliding into place
    cx, cy, vx, vy = goal_x, goal_y, 0.0, 0.0
    w = 3.0  # spring stiffness (rad/s)
    dz = cw * 0.1  # ignore wobbles smaller than this: a steady shot beats a twitchy one
    vmax, amax = cw * 0.75, cw * 1.6  # never faster than 3/4 of a frame per second, and ease in/out
    track = []
    for i in range(n):
        j = min(seg_end[i] - 1, i + look)
        tx, ty = targets[j]
        if i in cut_at:  # jump to the new speaker
            cx, cy, vx, vy = targets[i][0], targets[i][1], 0.0, 0.0
            goal_x, goal_y = tx, ty
        if abs(tx - goal_x) > dz:
            goal_x = tx
        if abs(ty - goal_y) > dz:
            goal_y = ty
        for _ in range(4):  # sub-steps for a stable spring
            dt = step / 4
            ax = max(-amax, min(amax, w * w * (goal_x - cx) - 2 * w * vx))
            ay = max(-amax, min(amax, w * w * (goal_y - cy) - 2 * w * vy))
            vx = max(-vmax, min(vmax, vx + ax * dt))
            vy = max(-vmax, min(vmax, vy + ay * dt))
            cx += vx * dt
            cy += vy * dt
        o = subject[i]["obs"].get(i)
        if o is not None:  # the speaker's head and shoulders stay completely in frame
            m = 1.2 * o[2]
            lo, hi = o[0] + m - cw / 2, o[0] - m + cw / 2
            if lo <= hi and not lo <= cx <= hi:
                cx, vx = min(max(cx, lo), hi), 0.0
            lo, hi = o[1] + 1.6 * o[2] - ch / 2, o[1] - 0.9 * o[2] + ch / 2
            if lo <= hi and not lo <= cy <= hi:
                cy, vy = min(max(cy, lo), hi), 0.0
        track.append((round(times[i], 3), int(min(max(0, cx - cw / 2), src_w - cw)),
                      int(min(max(0, cy - ch / 2), src_h - ch))))
    # keyframes for the FFmpeg expression; motion between them is interpolated, and each cut is a
    # pair of keyframes 1 ms apart (an instant jump)
    every = max(2, int(round(max(0.2, (end - start) / 90) / step)))
    keys = {i for i in range(0, n, every)} | {n - 1} | cut_at | {i - 1 for i in cut_at}
    keep = []
    for i in sorted(keys):
        if i in cut_at:
            keep.append((round(times[i] - 0.001, 3), track[i - 1][1], track[i - 1][2]))
        keep.append(track[i])
    keep = [k for k_i, k in enumerate(keep) if k_i == 0 or k[0] > keep[k_i - 1][0]]
    visible = len(main["obs"]) / n
    if log:
        others = sum(near) - 1
        log(f"Camera: wide shot {cw}x{ch}, streamer on screen {visible:.0%}"
            + (f", {others} other {'person' if others == 1 else 'people'} close by, {len(cut_at)} cut(s) to whoever is talking"
               if others else ""))
    return {"w": cw, "h": ch, "track": keep, "visible": visible, "switches": len(cut_at),
            "cuts": sorted(round(float(times[i]), 3) for i in cut_at)}


def _lerp_expr(track, k):
    """FFmpeg expression: linear interpolation of track[i][k] over t."""
    if len(track) == 1:
        return str(track[0][k])
    expr = str(track[-1][k])
    for i in range(len(track) - 2, -1, -1):
        t0, t1 = track[i][0], track[i + 1][0]
        v0, v1 = track[i][k], track[i + 1][k]
        if v1 == v0 or t1 - t0 < 0.005:  # equal, or a cut: hold, then jump at t1
            seg = str(v0)
        else:
            seg = f"{v0}+({v1 - v0})*(t-{t0})/{t1 - t0:.3f}"
        expr = f"if(lt(t\\,{t1})\\,{seg}\\,{expr})"
    return f"if(lt(t\\,{track[0][0]})\\,{track[0][k]}\\,{expr})"


def follow_filter(follow, out_w, out_h):
    x, y = _lerp_expr(follow["track"], 1), _lerp_expr(follow["track"], 2)
    return (f"crop={follow['w']}:{follow['h']}:x='{x}':y='{y}',scale={out_w}:{out_h}:flags=lanczos,"
            f"unsharp=5:5:0.5,setsar=1")
