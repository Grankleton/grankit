"""Local speech-to-text with word timestamps (faster-whisper, free, runs on your machine)."""
import json
import threading
import wave
from pathlib import Path

from . import config
from .media import ffmpeg

_model = None
_lock = threading.Lock()


def _get_model(force_cpu=False):
    global _model
    with _lock:
        if force_cpu or _model is None:
            from faster_whisper import WhisperModel
            device = "cpu" if force_cpu else config.WHISPER_DEVICE
            compute = "int8"
            if device == "auto":
                try:
                    import ctranslate2
                    device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
                except Exception:
                    device = "cpu"
            if device == "cuda":
                compute = "float16"
            _model = WhisperModel(config.WHISPER_MODEL, device=device, compute_type=compute,
                                  download_root=str(config.MODELS_DIR / "whisper"))
        return _model


def _read_wav(path):
    """16-bit mono 16 kHz WAV (as written by ffmpeg above) -> float32 numpy array in [-1, 1]."""
    import numpy as np
    with wave.open(str(path), "rb") as w:
        data = w.readframes(w.getnframes())
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


def _is_gpu_lib_error(e):
    m = str(e).lower()
    return any(k in m for k in ("cuda", "cublas", "cudnn", "libcu", ".so"))


def _run(model, audio, language, progress):
    # Pass the samples, not the path: faster-whisper's own file decoder breaks with PyAV >= 15
    # ("open() got an unexpected keyword argument 'metadata_errors'").
    segs_iter, info = model.transcribe(audio, language=language or None, word_timestamps=True,
                                       vad_filter=True, beam_size=5)
    total = info.duration or 1
    segments = []
    for s in segs_iter:
        words = [{"start": round(w.start, 2), "end": round(w.end, 2), "word": w.word.strip()}
                 for w in (s.words or []) if w.word.strip()]
        segments.append({"start": round(s.start, 2), "end": round(s.end, 2),
                         "text": s.text.strip(), "words": words})
        if progress:
            progress(min(1.0, s.end / total))
    return segments, info


def transcribe(video_path, cache_path, language=None, progress=None, log=None):
    """Returns {"language": str, "segments": [{start, end, text, words: [{start, end, word}]}]}"""
    cache_path = Path(cache_path)
    if cache_path.exists():
        if log:
            log("Using cached transcript")
        return json.loads(cache_path.read_text(encoding="utf-8"))

    wav = cache_path.with_suffix(".wav")
    try:  # the WAV is ~115 MB per hour of video: remove it even when the job fails or is deleted
        ffmpeg(["-i", video_path, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav], log)
        audio = _read_wav(wav)
        try:
            segments, info = _run(_get_model(), audio, language, progress)
        except RuntimeError as e:
            # WHISPER_DEVICE=auto picks CUDA whenever an NVIDIA GPU is visible, but the CUDA 12
            # libraries (cuBLAS/cuDNN) may not be installed. Fall back to CPU instead of failing.
            if config.WHISPER_DEVICE != "auto" or not _is_gpu_lib_error(e):
                raise
            if log:
                log(f"GPU transcription unavailable ({e}); falling back to CPU (slower)")
            segments, info = _run(_get_model(force_cpu=True), audio, language, progress)
    finally:
        wav.unlink(missing_ok=True)
    result = {"language": info.language, "segments": segments}
    cache_path.write_text(json.dumps(result), encoding="utf-8")
    return result


def words_between(transcript, start, end):
    """All words fully/partly inside [start, end], with times shifted so `start` is 0."""
    out = []
    for s in transcript["segments"]:
        if s["end"] < start or s["start"] > end:
            continue
        for w in s["words"]:
            if w["end"] <= start or w["start"] >= end:
                continue
            out.append({"start": max(0.0, w["start"] - start),
                        "end": min(end, w["end"]) - start, "word": w["word"]})
    return out
