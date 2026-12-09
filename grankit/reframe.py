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
