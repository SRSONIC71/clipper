import json
import os
import re
import subprocess
import threading
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.cam_detector import (
    detect_gameplay_focus,
    detect_streamer_webcam,
    identify_streamer_face,
    score_face_moments,
)
from backend.caption_gen import generate_smart_clip_metadata
from backend.media_engine import (
    capture_live_stream_chunk,
    clip_has_continuous_music,
    detect_highlight_clips,
    download_video_url,
    get_ffmpeg_exe,
    probe_video,
    render_clip,
    search_youtube,
)
from backend.music_gen import ensure_nocopy_viral_beat
from backend.thumbnail_gen import generate_viral_thumbnail
from backend.uploader import get_youtube_status, post_to_webhook, upload_to_youtube_shorts

BUG_KEYWORDS = {
    "bug", "bugs", "glitch", "glitches", "error", "fallo", "roto", "crash",
    "broken", "weird", "atravesando", "volando", "physics", "física", "fail",
}
CURIOSITY_KEYWORDS = {
    "secreto", "secretos", "oculto", "ocultos", "detalle", "detalles", "curiosidad",
    "curiosidades", "sabías", "sabias", "easter egg", "hidden", "detail", "details",
    "secret", "notice", "notaste", "referencia", "mapa", "vice city", "leonida",
}
HIGHLIGHT_KEYWORDS = {
    "brutal", "increíble", "increible", "locura", "épico", "epico", "insane",
    "crazy", "trailer", "lucia", "jason", "rockstar", "mejor", "impactante", "wow",
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "queries": [
        "GTA 6 curiosidades detalles ocultos",
        "GTA 6 bugs glitches momentos",
        "GTA 6 trailer analisis secretos",
        "GTA 6 Vice City mapa filtraciones",
    ],
    "streams": [],
    "stream_capture_sec": 60,
    "max_videos_per_run": 4,
    "clips_per_video": 4,
    "parallel_workers": 3,
    "max_video_duration_sec": 1800,
    "clip_duration_sec": 24,
    "framing": "blur_center",
    "auto_detect_cam": True,
    "cam_pos": "bottom",
    "skip_age_restricted": True,
    "secondary_filename": "",
    "brightness": 0.02,
    "contrast": 1.15,
    "saturation": 1.32,
    "watermark": "@ViceClipsrs",
    "custom_hook": "",
    "music_filename": "",
    "music_volume": 0.25,
    "gemini_api_key": "",
    "auto_upload_youtube": False,
    "youtube_privacy": "private",
    "webhook_url": "",
    "schedule_enabled": False,
    "schedule_interval_minutes": 60,
}


def _parse_vtt_time(ts: str) -> float:
    parts = ts.strip().replace(",", ".").split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(parts[0])


def parse_vtt_cues(vtt_path: Path) -> List[Dict[str, Any]]:
    """Parse a WebVTT file, removing YouTube rolling-caption duplicates and flash cues."""
    raw = vtt_path.read_text(encoding="utf-8", errors="replace")
    raw_cues: List[Dict[str, Any]] = []
    time_re = re.compile(
        r"(\d{1,2}:\d{2}:\d{2}[.,]\d{3}|\d{1,2}:\d{2}[.,]\d{3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[.,]\d{3}|\d{1,2}:\d{2}[.,]\d{3})"
    )

    cur_start: Optional[float] = None
    cur_end: Optional[float] = None
    buf: List[str] = []

    def _flush() -> None:
        nonlocal cur_start, cur_end, buf
        if cur_start is not None and cur_end is not None and buf:
            if cur_end - cur_start >= 0.22:
                text = " ".join(buf)
                text = re.sub(r"<[^>]+>", "", text)
                text = re.sub(r"\s+", " ", text).strip()
                if text:
                    raw_cues.append({"start": round(cur_start, 2), "end": round(cur_end, 2), "text": text})
        cur_start, cur_end, buf = None, None, []

    for line in raw.splitlines():
        s = line.strip()
        m = time_re.search(s)
        if m:
            _flush()
            cur_start = _parse_vtt_time(m.group(1))
            cur_end = _parse_vtt_time(m.group(2))
        elif not s:
            _flush()
        elif cur_start is not None and not s.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")):
            buf.append(s)
    _flush()

    # Strip rolling overlap where YouTube repeats the tail of the previous cue
    clean_cues: List[Dict[str, Any]] = []
    prev_words: List[str] = []
    for c in raw_cues:
        words = c["text"].split()
        low_words = [w.lower() for w in words]
        low_prev = [w.lower() for w in prev_words]
        overlap = 0
        max_ol = min(len(low_words), len(low_prev))
        for k in range(max_ol, 0, -1):
            if low_prev[-k:] == low_words[:k]:
                overlap = k
                break
        new_words = words[overlap:]
        if new_words:
            clean_text = " ".join(new_words)
            clean_cues.append({"start": c["start"], "end": c["end"], "text": clean_text})
            prev_words = words
    return clean_cues


def find_associated_vtt(video_path: Path) -> Optional[Path]:
    """Find a .vtt file downloaded alongside a video."""
    stem = video_path.stem
    candidates = sorted(video_path.parent.glob(f"{stem}*.vtt"))
    if not candidates:
        return None
    es = [c for c in candidates if ".es" in c.name.lower()]
    return es[0] if es else candidates[0]


def _cues_to_clip_subtitles(cues: List[Dict[str, Any]], clip_start: float, clip_end: float) -> List[Dict[str, Any]]:
    """Slice VTT cues into clean relative-time 5-word chunks for burned-in subtitles."""
    subs: List[Dict[str, Any]] = []
    for c in cues:
        if c["end"] <= clip_start or c["start"] >= clip_end:
            continue
        rel_s = max(0.0, c["start"] - clip_start)
        rel_e = min(clip_end - clip_start, c["end"] - clip_start)
        if rel_e - rel_s < 0.25:
            continue
        words = c["text"].split()
        if len(words) <= 6:
            subs.append({"start": round(rel_s, 2), "end": round(rel_e, 2), "text": c["text"]})
        else:
            mid = len(words) // 2
            mid_t = rel_s + (rel_e - rel_s) / 2.0
            subs.append({"start": round(rel_s, 2), "end": round(mid_t, 2), "text": " ".join(words[:mid])})
            subs.append({"start": round(mid_t, 2), "end": round(rel_e, 2), "text": " ".join(words[mid:])})
    return subs


def _analyze_with_gemini(
    api_key: str,
    video_title: str,
    cues: List[Dict[str, Any]],
    duration: float,
    num_clips: int,
    clip_len: float,
) -> Optional[List[Dict[str, Any]]]:
    """Ask Gemini API to pick the best curiosities, bugs, or highlights from the transcript."""
    if not api_key or not cues:
        return None

    transcript_lines = "\n".join(
        f"[{c['start']:.1f}s - {c['end']:.1f}s] {c['text']}" for c in cues[:260]
    )
    prompt = (
        f"Eres un editor experto de TikTok/Reels/Shorts sobre GTA 6.\n"
        f"Video: '{video_title}' (duración total: {duration:.1f}s).\n"
        f"Analiza esta transcripción y elige los {num_clips} mejores fragmentos de entre 14s y {int(clip_len + 8)}s "
        f"que destaquen curiosidades ocultas, bugs/glitches o momentos épicos de GTA 6.\n"
        f"Responde SOLO JSON válido con una lista de objetos con las claves:\n"
        f'  "start" (número), "end" (número), "category" ("curiosidad" | "bug" | "highlight"), '
        f'"hook_text" (máximo 7 palabras en español con emoji, ej: "👀 ¿NOTASTE ESTE DETALLE EN GTA 6?"), '
        f'"title" (título viral corto en español).\n\n'
        f"Transcripción:\n{transcript_lines}"
    )

    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4},
    }).encode("utf-8")

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
    req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        raw_txt = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(raw_txt)
        if isinstance(parsed, dict) and "clips" in parsed:
            parsed = parsed["clips"]
        if not isinstance(parsed, list):
            return None
        results: List[Dict[str, Any]] = []
        for item in parsed[:num_clips]:
            s = max(0.0, float(item.get("start", 0)))
            e = min(duration, float(item.get("end", s + clip_len)))
            if e - s < 8.0:
                e = min(duration, s + clip_len)
            cat = str(item.get("category", "curiosidad")).lower()
            if cat not in {"curiosidad", "bug", "highlight"}:
                cat = "curiosidad"
            results.append({
                "start": round(s, 2),
                "end": round(e, 2),
                "category": cat,
                "hook_text": str(item.get("hook_text", "🔥 DATO DE GTA 6")),
                "title": str(item.get("title", f"Detalle brutal de GTA 6 - {video_title[:45]}")),
                "subtitles": _cues_to_clip_subtitles(cues, s, e),
            })
        return results or None
    except Exception:
        return None


def _build_natural_hook(
    creator_name: str,
    video_title: str,
    custom_hook: str = "",
    idx: int = 0,
    is_gta6: bool = False,
) -> str:
    """Build natural social-media hook text adapted to the streamer and video."""
    if custom_hook and custom_hook.strip():
        return custom_hook.strip()
    creator = (creator_name or "").strip()
    title_low = (video_title or "").lower()
    if is_gta6:
        if creator and creator.lower() not in {"youtube", "live", "unknown"}:
            short_creator = "Vegetta" if "vegetta" in creator.lower() else creator.split()[0]
            if "big foot" in title_low or "bigfoot" in title_low:
                return f"{short_creator} busca al Big Foot en GTA 6"
            if "porqu" in title_low or "no voy a jugar" in title_low:
                return f"¿Por qué {short_creator} dice esto de GTA 6?"
            if "primera" in title_low or "aventura comienza" in title_low:
                return f"{short_creator} prueba el nuevo GTA 6"
            return f"{short_creator} jugando al nuevo GTA 6"
        clean_title = re.sub(r"[_|]+", " ", (video_title or "")).strip()
        if clean_title and len(clean_title) <= 44:
            return clean_title
        return "Probando el nuevo GTA 6"

    if creator and creator.lower() not in {"youtube", "live", "unknown", "stream", "streamer", "sample"}:
        short_creator = creator.split()[0]
        return f"Momento viral de {short_creator}"
    clean_title = re.sub(r"[_|]+", " ", (video_title or "")).strip()
    has_raw_stamp = bool(re.search(r"\b20\d{2}[-_ ]\d{2}[-_ ]\d{2}\b|\b[a-f0-9]{5,8}$", clean_title, re.IGNORECASE))
    if clean_title and not has_raw_stamp and len(clean_title) <= 42 and not clean_title.lower().startswith(("clip ", "stream ")):
        return clean_title
    return "Momento épico en directo"


def _extract_audio_peaks(video_path: Path, duration: float, min_gap: float = 20.0) -> List[Tuple[float, float]]:
    """Find top human-reaction audio peaks (laughter bursts, shock gasps, rage/shouts over calm setup)."""
    ffmpeg = get_ffmpeg_exe()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-i",
        str(video_path),
        "-vn",
        "-af",
        "asetnsamples=24000,astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
    except Exception:
        return []

    margin = min(10.0, max(1.0, duration * 0.06))
    raw_samples: List[Tuple[float, float]] = []
    cur_t = 0.0
    for line in (proc.stdout or "").splitlines():
        mt = re.search(r"pts_time:(\d+(?:\.\d+)?)", line)
        if mt:
            cur_t = float(mt.group(1))
            continue
        mv = re.search(r"lavfi\.astats\.Overall\.RMS_level=(-?\d+(?:\.\d+)?)", line)
        if mv and margin <= cur_t <= max(margin + 1.0, duration - margin):
            val = float(mv.group(1))
            if val > -72.0:
                raw_samples.append((cur_t, val))

    if not raw_samples:
        return []

    # Score emotional contrast vs trailing 4s baseline + rhythmic burst cadence (laughter / heated shouts),
    # while penalizing flat uniform loud background music without human dynamic variation
    sorted_vals = sorted(v for _, v in raw_samples)
    median_db = sorted_vals[len(sorted_vals) // 2]
    scored: List[Tuple[float, float]] = []
    for idx, (t, db) in enumerate(raw_samples):
        prev_db = raw_samples[idx - 1][1] if idx > 0 else median_db
        next_db = raw_samples[idx + 1][1] if idx + 1 < len(raw_samples) else median_db
        sustained_db = (db * 0.50) + (prev_db * 0.25) + (next_db * 0.25)

        trail = [raw_samples[j][1] for j in range(max(0, idx - 8), max(1, idx - 1))]
        baseline = sorted(trail)[len(trail) // 2] if trail else median_db
        contrast = max(0.0, sustained_db - baseline)

        win_local = [raw_samples[j][1] for j in range(max(0, idx - 3), min(len(raw_samples), idx + 4))]
        cadence_range = (max(win_local) - min(win_local)) if len(win_local) >= 3 else 0.0
        above_med = max(0.0, sustained_db - median_db)
        flat_music_penalty = 5.5 if cadence_range < 2.2 else 0.0

        reaction_score = (
            sustained_db
            + min(12.0, contrast * 1.15)
            + min(8.0, above_med * 0.70)
            + min(7.0, cadence_range * 0.48)
            - flat_music_penalty
        )
        scored.append((t, reaction_score))

    scored.sort(key=lambda x: x[1], reverse=True)
    peaks: List[Tuple[float, float]] = []
    for t, r_score in scored:
        if any(abs(t - pt) < min_gap for pt, _ in peaks):
            continue
        peaks.append((t, r_score))
        if len(peaks) >= 14:
            break
    return peaks


def _snap_window_to_cues(
    center_t: float,
    clip_len: float,
    duration: float,
    cues: List[Dict[str, Any]],
) -> Tuple[float, float]:
    """Build a coherent [start, end] clip keeping ~56% setup before the reaction peak and ~44% payoff after."""
    raw_start = max(0.0, center_t - clip_len * 0.56)
    raw_end = min(duration, raw_start + clip_len)
    if raw_end - raw_start < 12.0:
        raw_start = max(0.0, raw_end - clip_len)

    if not cues:
        return round(raw_start, 2), round(raw_end, 2)

    start_cue = min(cues, key=lambda c: abs(c["start"] - raw_start))
    snapped_start = start_cue["start"] if abs(start_cue["start"] - raw_start) <= 4.5 else raw_start

    target_end = min(duration, snapped_start + clip_len)
    end_candidates = [c for c in cues if snapped_start + 14.0 <= c["end"] <= min(duration, snapped_start + clip_len + 5.0)]
    if end_candidates:
        end_cue = min(end_candidates, key=lambda c: abs(c["end"] - target_end))
        snapped_end = end_cue["end"]
    else:
        snapped_end = target_end

    if snapped_end - snapped_start < 14.0:
        snapped_end = min(duration, snapped_start + clip_len)
    return round(snapped_start, 2), round(snapped_end, 2)


def analyze_video_for_autopilot(
    video_path: Path,
    video_title: str,
    num_clips: int = 4,
    clip_len: float = 24.0,
    gemini_api_key: str = "",
    creator_name: str = "",
    custom_hook: str = "",
    faces_dir: Optional[Path] = None,
    is_gta6: bool = False,
    skip_transcribe: bool = False,
) -> List[Dict[str, Any]]:
    """Detect coherent highlight clips combining audio excitement peaks, streamer face reactions, and clean subtitles."""
    info = probe_video(video_path)
    duration = float(info.get("duration") or 0.0)
    if duration <= 6.0:
        return []

    vtt_path = find_associated_vtt(video_path)
    cues = parse_vtt_cues(vtt_path) if vtt_path else []
    if not cues and not skip_transcribe and duration <= 120.0:
        try:
            from backend.speech_subs import transcribe_clip_subtitles
            sp_cues = transcribe_clip_subtitles(video_path, 0.0, duration, max_words_per_cue=3)
            if sp_cues:
                cues = sp_cues
        except Exception:
            pass

    cam_box = detect_streamer_webcam(video_path)
    if not creator_name and faces_dir is not None:
        id_match = identify_streamer_face(video_path, faces_dir, cam_box)
        if id_match:
            creator_name = id_match["name"]

    if gemini_api_key and cues:
        ai_picks = _analyze_with_gemini(gemini_api_key, video_title, cues, duration, num_clips, clip_len)
        if ai_picks:
            if custom_hook and custom_hook.strip():
                for item in ai_picks:
                    item["hook_text"] = custom_hook.strip()
            return ai_picks

    has_cam = bool(cam_box.get("found"))
    humor_words = (
        "jaja", "haha", "hehe", "me muero", "me cago", "buenísimo", "buenisimo",
        "chiste", "broma", "troleo", "payaso", "ridículo", "ridiculo", "lol",
        "lmao", "risa", "qué risa", "que risa", "gracioso",
    )
    shock_words = (
        "no puede ser", "nooo", "qué?!", "que?!", "quéee", "imposible", "wtf",
        "omg", "en serio", "mentira", "hostia", "ostia", "madre mía", "madre mia",
        "no me lo creo", "increíble", "increible", "alaaa", "cuidado", "no mames",
        "qué locura", "que locura", "brutal", "ayuda", "corre",
    )
    rage_words = (
        "estafa", "injusto", "vergüenza", "verguenza", "rabia", "enojado",
        "cabreado", "me da asco", "basura", "hartísimo", "hartisimo", "no aguanto",
        "basta", "mentiroso", "trampa", "robo", "maldito", "mierda", "joder",
        "no me jodas", "qué rabia", "que rabia",
    )
    story_words = (
        "te voy a contar", "les cuento", "una vez", "el otro día", "el otro dia",
        "recuerdo cuando", "me acuerdo", "historia", "anécdota", "anecdota",
        "lo que me pasó", "lo que me paso", "imagínate", "imaginate", "no vas a creer",
        "un día estaba", "un dia estaba", "cuando era", "storytime", "confieso",
        "sabías que", "sabias que", "resulta que", "entonces yo", "nunca conté", "nunca conte",
    )
    filler_words = ("commercial", "sponsor", "patrocin", "suscríbete", "suscribete", "volvemos", "starting soon", "pausa")

    def _score_emotion_text(win_cues: List[Dict[str, Any]]) -> Tuple[float, str]:
        text_blob = " ".join(str(c.get("text", "")) for c in win_cues)
        text_low = text_blob.lower()
        exclaim_bonus = min(4.5, (text_blob.count("!") + text_blob.count("?")) * 1.25)
        humor_hits = sum(1 for w in humor_words if w in text_low)
        shock_hits = sum(1 for w in shock_words if w in text_low)
        rage_hits = sum(1 for w in rage_words if w in text_low)
        story_hits = sum(1 for sw in story_words if sw in text_low)

        humor_b = min(8.0, humor_hits * 2.6)
        shock_b = min(8.0, shock_hits * 2.5)
        rage_b = min(8.0, rage_hits * 2.6)
        story_b = min(8.0, story_hits * 2.6)
        speech_b = min(4.8, len(win_cues) * 0.42)
        filler_pen = 9.0 if any(fw in text_low for fw in filler_words) else 0.0

        tag = "reaccion"
        best_dim = max((humor_b, "humor"), (shock_b, "sorpresa"), (rage_b, "enojo"), (story_b, "historia"), key=lambda x: x[0])
        if best_dim[0] >= 2.5:
            tag = best_dim[1]
        return (exclaim_bonus + humor_b + shock_b + rage_b + story_b + speech_b - filler_pen), tag

    # 1. Gather candidate peaks from human audio contrast bursts + transcript emotions + stories
    audio_peaks = _extract_audio_peaks(video_path, duration, min_gap=max(12.0, clip_len * 0.65))
    candidates: List[Dict[str, Any]] = []

    if audio_peaks:
        max_sc = max(sc for _, sc in audio_peaks)
        for peak_t, r_sc in audio_peaks:
            s, e = _snap_window_to_cues(peak_t, clip_len, duration, cues)
            win_cues = [c for c in cues if c["end"] > s and c["start"] < e]
            text_score, emo_tag = _score_emotion_text(win_cues) if win_cues else (0.0, "reaccion")
            audio_score = max(0.0, 12.5 - (max_sc - r_sc) * 0.95)
            weight = 1.25 if not has_cam else 1.0
            candidates.append({
                "start": s,
                "end": e,
                "base_score": audio_score * weight + text_score,
                "category": "story_anecdote" if emo_tag == "historia" else emo_tag,
                "emotion_tag": emo_tag,
                "subtitles": _cues_to_clip_subtitles(cues, s, e) if cues else [],
            })

    # 1b. Explicitly hunt for story/humor/rage setups in full transcript even when calm
    if cues:
        setup_triggers = story_words + humor_words[:6] + shock_words[:5]
        for cue in cues:
            c_low = str(cue.get("text", "")).lower()
            if any(sw in c_low for sw in setup_triggers):
                s = max(0.0, round(float(cue["start"]) - 1.5, 2))
                story_len = min(max(clip_len, 22.0), 42.0)
                e = min(duration, round(s + story_len, 2))
                if e - s < 10.0:
                    s = max(0.0, round(e - story_len, 2))
                if any(abs(c["start"] - s) < clip_len * 0.55 for c in candidates):
                    continue
                win_cues = [c for c in cues if c["end"] > s and c["start"] < e]
                text_score, emo_tag = _score_emotion_text(win_cues)
                candidates.append({
                    "start": s,
                    "end": e,
                    "base_score": 10.5 + text_score,
                    "category": "story_anecdote" if emo_tag == "historia" else emo_tag,
                    "emotion_tag": emo_tag,
                    "subtitles": _cues_to_clip_subtitles(cues, s, e),
                })

    # Fallback evenly spaced candidates if video had no audio peaks
    if not candidates:
        scene_clips = detect_highlight_clips(video_path, max_clips=max(num_clips * 2, 10))
        for sc in scene_clips:
            s, e = _snap_window_to_cues((sc["start"] + sc["end"]) / 2.0, clip_len, duration, cues)
            candidates.append({
                "start": s,
                "end": e,
                "base_score": 5.0,
                "category": "highlight",
                "emotion_tag": "reaccion",
                "subtitles": _cues_to_clip_subtitles(cues, s, e) if cues else [],
            })

    # 2. Check visual face reactions (smiles, motion, anti-frozen penalty)
    face_stats = score_face_moments(
        video_path,
        [(c["start"], c["end"]) for c in candidates],
        cam_box=cam_box,
    )
    for cand, fstat in zip(candidates, face_stats):
        motion = float(fstat.get("motion_score", 0.0))
        detail = float(fstat.get("detail_score", 0.05))
        static_penalty = -16.0 if (motion < 0.08 or detail < 0.015) else 0.0
        smile_boost = float(fstat.get("smile_ratio", 0.0)) * 7.0
        if has_cam:
            cand["face_ratio"] = fstat["face_ratio"]
            cand["smile_ratio"] = fstat["smile_ratio"]
            cand["score"] = cand["base_score"] + fstat["face_score"] + smile_boost + static_penalty
        else:
            cand["face_ratio"] = 0.0
            cand["smile_ratio"] = 0.0
            cand["score"] = cand["base_score"] + (motion * 5.0) + static_penalty

    # 2b. On long videos without VTT subtitles, transcribe ONLY top candidate windows so jokes/shock/rage words still count
    if not cues and not skip_transcribe and candidates:
        candidates.sort(key=lambda x: x["score"], reverse=True)
        top_probe_n = min(4, max(num_clips + 1, 3), len(candidates))
        try:
            from backend.speech_subs import transcribe_clip_subtitles
            for cand in candidates[:top_probe_n]:
                sp = transcribe_clip_subtitles(video_path, float(cand["start"]), float(cand["end"]), max_words_per_cue=3)
                if sp:
                    text_score, emo_tag = _score_emotion_text(sp)
                    cand["subtitles"] = sp
                    cand["emotion_tag"] = emo_tag
                    cand["category"] = "story_anecdote" if emo_tag == "historia" else emo_tag
                    cand["score"] += text_score
        except Exception:
            pass

    candidates.sort(key=lambda x: x["score"], reverse=True)
    min_gap = max(10.0, clip_len * 0.70)
    max_for_dur = 1 if duration < 18.0 else max(1, int(duration // min_gap))
    effective_limit = max(1, min(num_clips, max_for_dur))
    picked: List[Dict[str, Any]] = []
    for cand in candidates:
        if any(abs(cand["start"] - p["start"]) < min_gap for p in picked):
            continue
        idx = len(picked)
        hook = _build_natural_hook(creator_name, video_title, custom_hook, idx, is_gta6=is_gta6)
        smart_meta = generate_smart_clip_metadata(
            streamer_name=creator_name,
            subtitles=cand.get("subtitles", []),
            video_title=video_title,
            gemini_api_key=gemini_api_key,
            clip_index=idx + 1,
            is_gta6=is_gta6,
        )
        cand["hook_text"] = hook
        cand["streamer_name"] = creator_name
        cand["title"] = smart_meta["title"]
        cand["thumb_headline"] = smart_meta["thumb_headline"]
        cand["description"] = smart_meta["description"]
        cand["hashtags"] = smart_meta["hashtags"]
        picked.append(cand)
        if len(picked) >= effective_limit:
            break

    return picked


class AutopilotManager:
    """Multi-stream & multi-video parallel factory for automated GTA 6 clipping & uploading."""

    def __init__(self, base_dir: Path, data_dir: Path) -> None:
        self.base_dir = base_dir
        self.data_dir = data_dir
        self.sources_dir = data_dir / "sources"
        self.exports_dir = data_dir / "exports"
        self.music_dir = data_dir / "music"
        self.creds_dir = data_dir / "credentials"
        self.creds_dir.mkdir(parents=True, exist_ok=True)

        self.config_path = data_dir / "autopilot_config.json"
        self.state_path = data_dir / "autopilot_state.json"

        self.lock = threading.Lock()
        self.running = False
        self.current_step = "Inactivo"
        self.active_tasks: Dict[str, str] = {}
        self.logs: List[str] = []
        self._scheduler_started = False

    def load_config(self) -> Dict[str, Any]:
        cfg = dict(DEFAULT_CONFIG)
        if self.config_path.exists():
            try:
                cfg.update(json.loads(self.config_path.read_text(encoding="utf-8")))
            except Exception:
                pass
        if not cfg.get("gemini_api_key") and os.environ.get("GEMINI_API_KEY"):
            cfg["gemini_api_key"] = os.environ["GEMINI_API_KEY"]
        return cfg

    def save_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        cfg = self.load_config()
        cfg.update(updates)
        self.config_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        return cfg

    def load_state(self) -> Dict[str, Any]:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"processed_video_ids": [], "history": [], "last_run": None, "total_clips_generated": 0}

    def save_state(self, st: Dict[str, Any]) -> None:
        self.state_path.write_text(json.dumps(st, indent=2, ensure_ascii=False), encoding="utf-8")

    def log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        with self.lock:
            self.current_step = msg
            self.logs.append(line)
            if len(self.logs) > 120:
                self.logs.pop(0)

    def _set_task(self, task_key: str, desc: Optional[str]) -> None:
        with self.lock:
            if desc is None:
                self.active_tasks.pop(task_key, None)
            else:
                self.active_tasks[task_key] = desc

    def get_status(self) -> Dict[str, Any]:
        st = self.load_state()
        with self.lock:
            return {
                "running": self.running,
                "current_step": self.current_step,
                "active_tasks": list(self.active_tasks.values()),
                "logs": list(self.logs[-45:]),
                "config": self.load_config(),
                "last_run": st.get("last_run"),
                "processed_count": len(st.get("processed_video_ids", [])),
                "total_clips_generated": st.get("total_clips_generated", len(st.get("history", []))),
                "history": st.get("history", [])[:25],
                "youtube": get_youtube_status(self.creds_dir),
            }

    def start_scheduler(self) -> None:
        if self._scheduler_started:
            return
        self._scheduler_started = True

        def _loop() -> None:
            while True:
                time.sleep(30)
                cfg = self.load_config()
                if not cfg.get("schedule_enabled") or self.running:
                    continue
                st = self.load_state()
                last_run = st.get("last_run") or 0
                interval_min = max(10, int(cfg.get("schedule_interval_minutes", 60)))
                if time.time() - last_run >= interval_min * 60:
                    self.run_once_async()

        threading.Thread(target=_loop, daemon=True).start()

    def run_once_async(self) -> bool:
        with self.lock:
            if self.running:
                return False
            self.running = True
            self.active_tasks.clear()
        threading.Thread(target=self._run_pipeline, daemon=True).start()
        return True

    def _process_single_media(
        self,
        media_kind: str,
        item: Dict[str, Any],
        cfg: Dict[str, Any],
        music_path: Optional[Path],
        secondary_path: Optional[Path],
    ) -> int:
        """Download or capture one stream/video, analyze highlights, render clips, and upload."""
        task_key = f"{media_kind}_{uuid.uuid4().hex[:6]}"
        label = item.get("title") or item.get("url") or "Media"
        created_count = 0

        try:
            if media_kind == "stream":
                stream_url = item["url"]
                dur = int(cfg.get("stream_capture_sec", 60))
                self._set_task(task_key, f"🔴 Stream: {stream_url[:36]}")
                self.log(f"Capturando stream en vivo ({dur}s): {stream_url}")
                cap = capture_live_stream_chunk(self.base_dir, stream_url, self.sources_dir, duration_sec=dur)
                saved_path = cap["path"]
                vid_id = f"stream_{cap['id']}_{int(time.time())}"
                title = cap["title"]
                source_url = stream_url
            else:
                vid_id = item["id"]
                title = item["title"]
                source_url = item["url"]
                self._set_task(task_key, f"⬇ Video: {title[:34]}")
                self.log(f"Descargando video: {title[:55]}...")
                saved_path = download_video_url(self.base_dir, source_url, self.sources_dir)

            self._set_task(task_key, f"🧠 Analizando caras y audio: {title[:28]}")
            clips = analyze_video_for_autopilot(
                saved_path,
                title,
                num_clips=max(1, min(15, int(cfg.get("clips_per_video", 4)))),
                clip_len=float(cfg.get("clip_duration_sec", 24)),
                gemini_api_key=str(cfg.get("gemini_api_key", "")).strip(),
                creator_name=str(item.get("channel") or ""),
                custom_hook=str(cfg.get("custom_hook", "")),
                faces_dir=self.data_dir / "faces",
            )
            if not clips:
                self.log(f"Sin fragmentos válidos en {title[:45]}")
                return 0

            cam_info: Optional[Dict[str, Any]] = None
            if cfg.get("auto_detect_cam", True):
                try:
                    cam_info = detect_streamer_webcam(saved_path)
                    if cam_info.get("found"):
                        self.log(
                            f"📷 Cámara de streamer detectada ({cam_info.get('corner')}, conf={cam_info.get('confidence')})"
                        )
                except Exception:
                    cam_info = None

            use_cam = bool(cam_info and cam_info.get("found"))
            chosen_framing = "streamer_cam" if use_cam else cfg.get("framing", "blur_center")

            for idx, clip in enumerate(clips, start=1):
                self._set_task(task_key, f"🎬 Editando {idx}/{len(clips)}: {title[:26]}")
                out_name = f"auto_{clip['category']}_{vid_id[:16]}_{idx}_{uuid.uuid4().hex[:4]}.mp4"
                out_path = self.exports_dir / out_name

                focus = detect_gameplay_focus(saved_path, clip["start"], clip["end"], cam_info)
                eff_music = music_path
                eff_music_vol = float(cfg.get("music_volume", 0.20))
                if eff_music is None and not clip_has_continuous_music(saved_path, clip["start"], clip["end"]):
                    eff_music = ensure_nocopy_viral_beat(self.music_dir)
                    eff_music_vol = 0.14

                settings = {
                    "start": clip["start"],
                    "end": clip["end"],
                    "framing": chosen_framing,
                    "cam_x": cam_info.get("cam_x", 0.015) if use_cam else 0.015,
                    "cam_y": cam_info.get("cam_y", 0.66) if use_cam else 0.66,
                    "cam_w": cam_info.get("cam_w", 0.26) if use_cam else 0.26,
                    "cam_h": cam_info.get("cam_h", 0.32) if use_cam else 0.32,
                    "cam_pos": cfg.get("cam_pos", "top"),
                    "pan_x": focus.get("focus_x", 0.5),
                    "focus_x": focus.get("focus_x", 0.5),
                    "focus_y": focus.get("focus_y", 0.5),
                    "auto_zoom": True,
                    "brightness": float(cfg.get("brightness", 0.02)),
                    "contrast": float(cfg.get("contrast", 1.15)),
                    "saturation": float(cfg.get("saturation", 1.32)),
                    "speed": 1.0,
                    "fps": 30,
                    "orig_volume": 1.0,
                    "music_volume": eff_music_vol,
                    "hook_text": clip["hook_text"],
                    "hook_color": "#FFFFFF",
                    "hook_bg": True,
                    "watermark": cfg.get("watermark", ""),
                    "sub_color": "#FFE600",
                    "sub_size": 70,
                    "sub_style": "outline",
                    "subtitles": clip.get("subtitles", []),
                }
                render_clip(
                    saved_path,
                    out_path,
                    settings,
                    music_path=eff_music,
                    secondary_path=secondary_path,
                )

                smart_meta = generate_smart_clip_metadata(
                    streamer_name=clip.get("streamer_name") or item.get("channel") or "",
                    subtitles=clip.get("subtitles", []),
                    video_title=title,
                    source_url=source_url,
                    gemini_api_key=str(cfg.get("gemini_api_key", "")).strip(),
                    clip_index=idx,
                )
                clip_title = clip.get("title") or smart_meta["title"]
                hashtags = clip.get("hashtags") or smart_meta["hashtags"]
                description = clip.get("description") or smart_meta["description"]
                thumb_headline = clip.get("thumb_headline") or smart_meta["thumb_headline"]

                cover_path = self.data_dir / "thumbs" / f"cover_{out_path.stem}.jpg"
                try:
                    generate_viral_thumbnail(
                        out_path,
                        cover_path,
                        headline=thumb_headline,
                        streamer_name=clip.get("streamer_name") or item.get("channel") or "",
                        cam_box=cam_info,
                        faces_dir=self.data_dir / "faces",
                        source_path=saved_path,
                        timestamp_sec=(clip["start"] + clip["end"]) / 2.0,
                    )
                except Exception:
                    pass

                meta = {
                    "clip_filename": out_name,
                    "source_filename": saved_path.name,
                    "start": clip["start"],
                    "end": clip["end"],
                    "streamer_name": clip.get("streamer_name") or item.get("channel") or "",
                    "title": clip_title,
                    "thumb_headline": thumb_headline,
                    "description": description,
                    "hashtags": hashtags,
                    "category": clip["category"],
                    "source_url": source_url,
                    "created_at": time.time(),
                    "upload_status": "ready_local",
                }

                if cfg.get("auto_upload_youtube"):
                    yt_st = get_youtube_status(self.creds_dir)
                    if yt_st["is_authorized"]:
                        try:
                            self._set_task(task_key, f"🚀 Subiendo YT {idx}/{len(clips)}")
                            up = upload_to_youtube_shorts(
                                self.creds_dir,
                                out_path,
                                clip_title,
                                description,
                                privacy_status=cfg.get("youtube_privacy", "private"),
                                thumbnail_path=cover_path if cover_path.exists() else None,
                            )
                            meta["upload_status"] = f"youtube:{up.get('url', 'ok')}"
                            self.log(f"Publicado en YT Shorts: {up.get('url')}")
                        except Exception as exc:
                            meta["upload_status"] = f"youtube_error:{exc}"
                            self.log(f"Error YT Shorts: {exc}")

                webhook = str(cfg.get("webhook_url") or "").strip()
                if webhook:
                    try:
                        post_to_webhook(webhook, out_path, meta)
                        meta["upload_status"] = "webhook_sent"
                        self.log(f"Enviado a Webhook: {out_name}")
                    except Exception as exc:
                        self.log(f"Error Webhook: {exc}")

                (self.exports_dir / f"{out_path.stem}.json").write_text(
                    json.dumps(meta, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )

                with self.lock:
                    st = self.load_state()
                    st.setdefault("history", []).insert(0, meta)
                    st["history"] = st["history"][:100]
                    st["total_clips_generated"] = int(st.get("total_clips_generated", 0)) + 1
                    self.save_state(st)

                created_count += 1

            if media_kind == "video":
                with self.lock:
                    st = self.load_state()
                    ids = st.setdefault("processed_video_ids", [])
                    if vid_id not in ids:
                        ids.append(vid_id)
                    st["processed_video_ids"] = ids[-500:]
                    self.save_state(st)

            self.log(f"✔ Terminado '{title[:40]}': {created_count} clips generados")
            return created_count
        except Exception as exc:
            err_msg = str(exc)
            if "restricción de edad" in err_msg.lower() or "confirm your age" in err_msg.lower():
                self.log(f"⏭ Omitido (+18 con restricción de edad): {label[:45]}")
                if media_kind == "video" and item.get("id"):
                    with self.lock:
                        st = self.load_state()
                        ids = st.setdefault("processed_video_ids", [])
                        if item["id"] not in ids:
                            ids.append(item["id"])
                        st["processed_video_ids"] = ids[-500:]
                        self.save_state(st)
            else:
                self.log(f"✖ Error procesando '{label[:40]}': {err_msg}")
            return created_count
        finally:
            self._set_task(task_key, None)

    def _run_pipeline(self) -> None:
        try:
            cfg = self.load_config()
            st = self.load_state()
            seen_ids = set(st.get("processed_video_ids", []))
            queries = [q.strip() for q in cfg.get("queries", []) if q.strip()]
            streams = [s.strip() for s in cfg.get("streams", []) if s.strip()]
            max_videos = max(0, min(25, int(cfg.get("max_videos_per_run", 4))))
            max_dur = int(cfg.get("max_video_duration_sec", 1800))
            workers = max(1, min(6, int(cfg.get("parallel_workers", 3))))

            self.log(f"🚀 Fábrica Multi-Stream/Multi-Video iniciada ({workers} hilos en paralelo)...")

            jobs_to_run: List[tuple] = []
            for s_url in streams:
                jobs_to_run.append(("stream", {"url": s_url, "title": s_url}))

            picked_videos: List[Dict[str, Any]] = []
            if max_videos > 0 and queries:
                for q in queries:
                    if len(picked_videos) >= max_videos:
                        break
                    self.log(f"Buscando videos: '{q}'...")
                    try:
                        skip_18 = bool(cfg.get("skip_age_restricted", True))
                        results = search_youtube(self.base_dir, q, limit=10, skip_age_restricted=skip_18)
                    except Exception as exc:
                        self.log(f"Error buscando '{q}': {exc}")
                        continue

                    for item in results:
                        vid_id = item.get("id")
                        dur = float(item.get("duration") or 0)
                        if not vid_id or vid_id in seen_ids:
                            continue
                        if dur > 0 and dur > max_dur:
                            continue
                        if any(v["id"] == vid_id for v in picked_videos):
                            continue
                        picked_videos.append(item)
                        if len(picked_videos) >= max_videos:
                            break

            for v in picked_videos:
                jobs_to_run.append(("video", v))

            if not jobs_to_run:
                self.log("No hay streams configurados ni videos nuevos sin procesar.")
                with self.lock:
                    cur_st = self.load_state()
                    cur_st["last_run"] = time.time()
                    self.save_state(cur_st)
                return

            music_path = None
            if cfg.get("music_filename"):
                mp = self.music_dir / Path(cfg["music_filename"]).name
                if mp.exists():
                    music_path = mp

            secondary_path = None
            if cfg.get("secondary_filename"):
                sp = self.sources_dir / Path(cfg["secondary_filename"]).name
                if sp.exists():
                    secondary_path = sp

            total_created = 0
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [
                    pool.submit(self._process_single_media, kind, item, cfg, music_path, secondary_path)
                    for kind, item in jobs_to_run
                ]
                for fut in as_completed(futures):
                    total_created += fut.result()

            with self.lock:
                cur_st = self.load_state()
                cur_st["last_run"] = time.time()
                self.save_state(cur_st)

            self.log(f"🏁 Ciclo completado: {total_created} clips nuevos generados.")
        except Exception as exc:
            self.log(f"Error general en Piloto Automático: {exc}")
        finally:
            with self.lock:
                self.running = False
                self.active_tasks.clear()
