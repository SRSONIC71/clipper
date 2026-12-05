"""Automatic lightweight CPU Speech-to-Text subtitle generator using normalized 16kHz PCM."""
import logging
import subprocess
import tempfile
import threading
import wave
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

from backend.media_engine import get_ffmpeg_exe

_LOG = logging.getLogger(__name__)
_MODEL_LOCK = threading.Lock()
_MODEL_INSTANCE: Any = None


def _get_whisper_model() -> Any:
    """Lazy-load quantized base Whisper model cleanly on CPU without PyTorch."""
    global _MODEL_INSTANCE
    if _MODEL_INSTANCE is not None:
        return _MODEL_INSTANCE
    with _MODEL_LOCK:
        if _MODEL_INSTANCE is None:
            from faster_whisper import WhisperModel

            _MODEL_INSTANCE = WhisperModel(
                "base",
                device="cpu",
                compute_type="int8",
                cpu_threads=2,
            )
    return _MODEL_INSTANCE


def _extract_pcm_16k(
    video_path: Path,
    start_sec: float,
    span: float,
    vocal_focus: bool = True,
) -> np.ndarray | None:
    """Extract normalized 16kHz mono float32 PCM directly via ffmpeg + wave (bypasses PyAV)."""
    ffmpeg = get_ffmpeg_exe()
    af_chain = "highpass=f=150,lowpass=f=3800,dynaudnorm=f=150:g=11" if vocal_focus else "dynaudnorm=f=150:g=11"
    with tempfile.TemporaryDirectory() as tmp_dir:
        wav_path = Path(tmp_dir) / "clip_audio.wav"
        proc = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-y",
                "-ss",
                f"{max(0.0, float(start_sec)):.2f}",
                "-t",
                f"{span:.2f}",
                "-i",
                str(video_path),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-af",
                af_chain,
                "-f",
                "wav",
                str(wav_path),
            ],
            capture_output=True,
            timeout=35,
        )
        if proc.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size < 1600:
            return None
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.readframes(wf.getnframes())
        if not frames:
            return None
        pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        if pcm.size < 800:
            return None
        return pcm


_NOISE_SUBS = (
    "subtítulos", "subtitulos", "gracias por ver", "amara.org",
    "suscríbete", "suscribete", "music", "música", "applause", "aplausos",
    "singing", "cantando", "thank you for watching", "thanks for watching", "♪",
)


def _is_confident_segment(seg: Any) -> bool:
    """Reject music/noise Whisper hallucinations so bad subtitles are never burned in."""
    if float(getattr(seg, "no_speech_prob", 0.0) or 0.0) > 0.55:
        return False
    if float(getattr(seg, "avg_logprob", 0.0) or 0.0) < -0.95:
        return False
    if float(getattr(seg, "compression_ratio", 1.0) or 1.0) > 2.35:
        return False
    txt = str(getattr(seg, "text", "") or "").strip().lower()
    if not txt or len(txt) < 2 or any(n in txt for n in _NOISE_SUBS):
        return False
    words = list(getattr(seg, "words", None) or [])
    if words:
        probs = [float(getattr(w, "probability", 1.0) or 0.0) for w in words if str(getattr(w, "word", "")).strip()]
        if probs and (sum(probs) / len(probs)) < 0.42:
            return False
    return True


def _collect_cues(segments: Any, span: float, max_words_per_cue: int) -> List[Dict[str, Any]]:
    cues: List[Dict[str, Any]] = []
    for seg in segments:
        if not _is_confident_segment(seg):
            continue
        words = list(getattr(seg, "words", None) or [])
        if words:
            chunk: List[Any] = []
            for w in words:
                txt = str(getattr(w, "word", "")).strip()
                if not txt:
                    continue
                chunk.append(w)
                if len(chunk) >= max_words_per_cue or txt.endswith((".", "!", "?", ",")):
                    c_start = max(0.0, float(chunk[0].start))
                    c_end = min(span, max(c_start + 0.35, float(chunk[-1].end)))
                    avg_p = sum(float(getattr(x, "probability", 1.0) or 0.0) for x in chunk) / len(chunk)
                    joined = " ".join(str(x.word).strip() for x in chunk).strip()
                    if joined and avg_p >= 0.38:
                        cues.append({"start": round(c_start, 2), "end": round(c_end, 2), "text": joined})
                    chunk = []
            if chunk:
                c_start = max(0.0, float(chunk[0].start))
                c_end = min(span, max(c_start + 0.35, float(chunk[-1].end)))
                avg_p = sum(float(getattr(x, "probability", 1.0) or 0.0) for x in chunk) / len(chunk)
                joined = " ".join(str(x.word).strip() for x in chunk).strip()
                if joined and avg_p >= 0.38:
                    cues.append({"start": round(c_start, 2), "end": round(c_end, 2), "text": joined})
        else:
            raw_text = str(getattr(seg, "text", "")).strip()
            if not raw_text:
                continue
            s_t = max(0.0, float(seg.start))
            e_t = min(span, max(s_t + 0.5, float(seg.end)))
            cues.append({"start": round(s_t, 2), "end": round(e_t, 2), "text": raw_text})
    return cues


def transcribe_clip_subtitles(
    video_path: Path,
    start_sec: float,
    end_sec: float,
    max_words_per_cue: int = 3,
    allow_over_music: bool = False,
) -> List[Dict[str, Any]]:
    """Extract clip audio [start_sec, end_sec] and return confident pop-in subtitle cues (skipping music-dominant songs)."""
    span = max(0.5, float(end_sec) - float(start_sec))
    try:
        if not allow_over_music:
            from backend.media_engine import analyze_audio_profile

            prof = analyze_audio_profile(video_path, float(start_sec), float(end_sec))
            if prof.get("is_music_dominant"):
                _LOG.info(
                    "Skipping Whisper subtitles on music-dominant segment %s (sustain=%s, rms_cv=%s)",
                    video_path.name,
                    prof.get("sustain"),
                    prof.get("rms_cv"),
                )
                return []

        pcm = _extract_pcm_16k(video_path, start_sec, span, vocal_focus=True)
        if pcm is None:
            return []

        model = _get_whisper_model()
        try:
            segments, _ = model.transcribe(
                pcm,
                beam_size=2,
                vad_filter=True,
                word_timestamps=True,
                condition_on_previous_text=False,
                no_speech_threshold=0.58,
                log_prob_threshold=-0.95,
            )
            return _collect_cues(segments, span, max_words_per_cue)
        except Exception as vad_exc:
            _LOG.warning("Whisper attempt failed on %s: %s", video_path.name, vad_exc)
            return []
    except Exception as exc:
        _LOG.warning("transcribe_clip_subtitles failed on %s: %s", video_path.name, exc)
        return []
