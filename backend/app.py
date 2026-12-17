import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.autopilot import AutopilotManager, analyze_video_for_autopilot
from backend.cam_detector import (
    capture_streamer_face_from_video,
    detect_baked_subtitles,
    detect_gameplay_focus,
    detect_streamer_webcam,
    identify_streamer_face,
    save_streamer_face_image,
)
from backend.caption_gen import generate_smart_clip_metadata
from backend.media_engine import (
    analyze_audio_profile,
    capture_live_stream_chunk,
    clip_has_continuous_music,
    detect_highlight_clips,
    download_video_url,
    download_vod_slices,
    ensure_browser_h264,
    extract_kick_channel_slug,
    fetch_featured_viral_clips,
    fetch_kick_clips,
    fetch_kick_live_streams,
    fetch_kick_videos,
    fetch_twitch_clips,
    fetch_twitch_vods,
    generate_thumbnail,
    get_ffmpeg_exe,
    is_long_vod_url,
    is_youtube_url,
    probe_video,
    render_clip,
    resolve_kick_channel_live,
    search_youtube,
    validate_public_http_url,
)
from backend.music_gen import ensure_nocopy_viral_beat
from backend.speech_subs import transcribe_clip_subtitles
from backend.thumbnail_gen import generate_viral_thumbnail
from backend.uploader import (
    authorize_youtube_local,
    get_youtube_status,
    inspect_cookies_txt,
    save_manual_oauth_client,
    upload_to_youtube_shorts,
)

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "workspace_data"
SOURCES_DIR = DATA_DIR / "sources"
EXPORTS_DIR = DATA_DIR / "exports"
THUMBS_DIR = DATA_DIR / "thumbs"
MUSIC_DIR = DATA_DIR / "music"
FACES_DIR = DATA_DIR / "faces"
CREDS_DIR = DATA_DIR / "credentials"
SESSIONS_DIR = DATA_DIR / "sessions"
SHOWCASE_DIR = DATA_DIR / "showcase"
STATIC_DIR = BASE_DIR / "static"
MAINTENANCE_FLAG_FILE = DATA_DIR / ".maintenance"


def _is_maintenance_active() -> bool:
    return os.environ.get("MAINTENANCE_MODE", "0") == "1" or MAINTENANCE_FLAG_FILE.exists()

for _d in (SOURCES_DIR, EXPORTS_DIR, THUMBS_DIR, MUSIC_DIR, FACES_DIR, CREDS_DIR, SHOWCASE_DIR, STATIC_DIR):
    _d.mkdir(parents=True, exist_ok=True)

PUBLIC_SESSIONS = os.environ.get("PUBLIC_SESSIONS", "0") == "1"
if PUBLIC_SESSIONS:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}

JOBS_LOCK = threading.Lock()
JOBS: Dict[str, Dict[str, Any]] = {}
_HEAVY_JOB_SEM = threading.Semaphore(2)
MAX_USER_QUOTA_BYTES = 1024 * 1024 * 1024  # 1 GB máximo por persona
MAX_VIDEO_UPLOAD_BYTES = MAX_USER_QUOTA_BYTES
_YOUTUBE_PUBLIC_DISABLED_MSG = (
    "Los enlaces directos de YouTube están desactivados en la web pública porque YouTube bloquea servidores cloud. "
    "Sube tu video (.mp4, hasta 1 GB) directo aquí o explora/pega clips de Kick o Twitch."
)
_QUOTA_EXCEEDED_MSG = (
    "⚠️ Llegaste al límite de 1 GB por persona. Tienes que borrar videos o clips anteriores en tu biblioteca o en 'Clips Listos' si no, no podrás seguir creando o subiendo clips."
)

# Anti-bot / Anti-DDoS rate-limit state & discovery cache
_RATE_LOCK = threading.Lock()
_IP_HITS: Dict[str, List[float]] = {}
_IP_HEAVY_HITS: Dict[str, List[float]] = {}
_IP_CHUNK_HITS: Dict[str, List[float]] = {}
_NEW_SID_HITS: Dict[str, List[float]] = {}
_DISCOVER_CACHE: Dict[str, tuple[float, List[Dict[str, Any]]]] = {}
_FEATURED_CACHE: Dict[str, Any] = {"ts": 0.0, "items": []}
_CURRENT_CLIENT_IP: ContextVar[str] = ContextVar("_CURRENT_CLIENT_IP", default="local")
_MOD_KEY_FILE = DATA_DIR / ".mod_key"
_MOD_PASS_FILE = DATA_DIR / ".mod_pass"
_MOD_AUTH_FAILS: Dict[str, List[float]] = {}
_VISITORS_LOCK = threading.Lock()
_ACTIVE_VISITORS: Dict[str, Dict[str, Any]] = {}


_EPHEMERAL_MOD_KEY: str = ""


def _get_mod_key() -> str:
    global _EPHEMERAL_MOD_KEY
    env_k = (os.environ.get("MOD_ADMIN_KEY") or "").strip()
    if len(env_k) >= 12:
        return env_k
    try:
        if _MOD_KEY_FILE.exists():
            stored = _MOD_KEY_FILE.read_text(encoding="utf-8").strip()
            if len(stored) >= 12:
                return stored
        new_key = "vcmod_" + secrets.token_hex(12)
        _MOD_KEY_FILE.write_text(new_key, encoding="utf-8")
        try:
            os.chmod(_MOD_KEY_FILE, 0o600)
        except Exception:
            pass
        return new_key
    except Exception:
        if not _EPHEMERAL_MOD_KEY:
            _EPHEMERAL_MOD_KEY = "vcmod_" + secrets.token_hex(12)
        return _EPHEMERAL_MOD_KEY


def _verify_mod_key(candidate: str) -> str:
    expected = _get_mod_key()
    if not candidate or not secrets.compare_digest(candidate, expected):
        raise HTTPException(status_code=404, detail="Not Found")
    return expected


def _mod_sign_cookie(mod_key: str, exp_ts: int) -> str:
    msg = f"{mod_key}:{exp_ts}".encode("utf-8")
    sig = hmac.new(mod_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{exp_ts}.{sig}"


def _is_mod_authenticated(request: Request, mod_key: str) -> bool:
    cookie = (request.cookies.get("vice_mod_auth") or "").strip()
    if "." not in cookie:
        return False
    exp_str, sig = cookie.split(".", 1)
    try:
        exp_ts = int(exp_str)
    except ValueError:
        return False
    if exp_ts < int(time.time()):
        return False
    expected = _mod_sign_cookie(mod_key, exp_ts)
    return secrets.compare_digest(cookie, expected)


def _require_mod_auth(request: Request, mod_key: str) -> str:
    expected_key = _verify_mod_key(mod_key)
    if not _is_mod_authenticated(request, expected_key):
        raise HTTPException(status_code=401, detail="Autenticación requerida")
    return expected_key


def _hash_mod_pass(password: str, salt_hex: Optional[str] = None) -> str:
    salt = salt_hex or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 120_000).hex()
    return f"{salt}:{dk}"


def _check_mod_pass(password: str) -> bool:
    if not _MOD_PASS_FILE.exists():
        return False
    stored = _MOD_PASS_FILE.read_text(encoding="utf-8").strip()
    if ":" not in stored:
        return False
    salt_hex, _ = stored.split(":", 1)
    return secrets.compare_digest(_hash_mod_pass(password, salt_hex), stored)


def _record_visitor(ws_sid: str, client_ip: str, path: str, ua: str) -> None:
    if path.startswith(("/static/", "/mod/", "/api/mod/", "/favicon", "/site.webmanifest", "/robots.txt", "/sitemap.xml")):
        return
    now = time.time()
    vkey = ws_sid if (ws_sid and ws_sid != "local") else client_ip
    with _VISITORS_LOCK:
        _ACTIVE_VISITORS[vkey] = {
            "sid": ws_sid,
            "ip": client_ip,
            "last_seen": now,
            "last_path": path[:80],
            "ua": ua[:70],
        }
        if len(_ACTIVE_VISITORS) > 600:
            cutoff = now - 3600.0
            stale = [k for k, v in _ACTIVE_VISITORS.items() if float(v.get("last_seen", 0.0)) < cutoff]
            for k in stale:
                _ACTIVE_VISITORS.pop(k, None)


def _warm_featured_cache() -> None:
    try:
        items = fetch_featured_viral_clips(BASE_DIR, limit=12)
        if items:
            _FEATURED_CACHE["ts"] = time.time()
            _FEATURED_CACHE["items"] = items
    except Exception:
        pass


if PUBLIC_SESSIONS:
    threading.Thread(target=_warm_featured_cache, daemon=True).start()
MAX_CHUNK_BYTES = 8 * 1024 * 1024
MAX_AUDIO_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_IMAGE_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_TEXT_UPLOAD_BYTES = 1 * 1024 * 1024

AUTOPILOT = AutopilotManager(BASE_DIR, DATA_DIR)
if not PUBLIC_SESSIONS:
    AUTOPILOT.start_scheduler()


@dataclass
class SessionPaths:
    sid: str
    sources_dir: Path
    exports_dir: Path
    thumbs_dir: Path
    faces_dir: Path
    creds_dir: Path
    music_dir: Path

    @property
    def cookies_file(self) -> Path:
        return self.creds_dir / "cookies.txt"


DEFAULT_WS = SessionPaths(
    sid="local",
    sources_dir=SOURCES_DIR,
    exports_dir=EXPORTS_DIR,
    thumbs_dir=THUMBS_DIR,
    faces_dir=FACES_DIR,
    creds_dir=CREDS_DIR,
    music_dir=MUSIC_DIR,
)
_CURRENT_WS: ContextVar[Optional[SessionPaths]] = ContextVar("_CURRENT_WS", default=None)


def _get_ws() -> SessionPaths:
    return _CURRENT_WS.get() or DEFAULT_WS


def _make_session_ws(sid: str) -> SessionPaths:
    root = SESSIONS_DIR / sid
    ws = SessionPaths(
        sid=sid,
        sources_dir=root / "sources",
        exports_dir=root / "exports",
        thumbs_dir=root / "thumbs",
        faces_dir=root / "faces",
        creds_dir=root / "credentials",
        music_dir=root / "music",
    )
    for d in (ws.sources_dir, ws.exports_dir, ws.thumbs_dir, ws.faces_dir, ws.creds_dir, ws.music_dir):
        d.mkdir(parents=True, exist_ok=True)
    try:
        (root / ".last_seen").write_text(str(time.time()), encoding="utf-8")
    except Exception:
        pass
    return ws


def _touch_file(path: Path) -> None:
    """Refresh file mtime when actively viewed or clipped so idle cleanup does not delete in-use files."""
    try:
        os.utime(path, None)
    except OSError:
        pass


def _purge_source_with_sidecars(src_file: Path, thumbs_dir: Path) -> None:
    stem = src_file.stem
    src_file.unlink(missing_ok=True)
    if thumbs_dir.exists():
        (thumbs_dir / f"src_{stem}.jpg").unlink(missing_ok=True)
    for vtt in src_file.parent.glob(f"{stem}*.vtt"):
        vtt.unlink(missing_ok=True)


def _enforce_disk_headroom() -> None:
    """If disk fills up (>75% used or <5 GB free), delete oldest unused videos & exports across idle sessions."""
    try:
        base_dir = SESSIONS_DIR if PUBLIC_SESSIONS else DATA_DIR
        usage = shutil.disk_usage(base_dir)
        used_ratio = usage.used / max(1, usage.total)
        free_gb = usage.free / (1024 ** 3)
        if used_ratio < 0.75 and free_gb >= 5.0:
            return

        with JOBS_LOCK:
            active_sids = {j.get("sid") for j in JOBS.values() if j.get("status") == "running"}
        cutoff_recent = time.time() - 180  # Protect files touched in last 3 minutes

        victims: List[tuple[float, str, Path, Path]] = []
        if PUBLIC_SESSIONS and SESSIONS_DIR.exists():
            for sess in SESSIONS_DIR.iterdir():
                if not sess.is_dir() or sess.name in active_sids:
                    continue
                thumbs_dir = sess / "thumbs"
                for folder_name in ("sources", "exports"):
                    folder = sess / folder_name
                    if not folder.exists():
                        continue
                    for f in folder.iterdir():
                        if not f.is_file():
                            continue
                        try:
                            mt = f.stat().st_mtime
                        except OSError:
                            continue
                        if mt < cutoff_recent:
                            victims.append((mt, folder_name, f, thumbs_dir))

        victims.sort(key=lambda item: item[0])
        for _, kind, f, thumbs_dir in victims:
            if kind == "sources":
                _purge_source_with_sidecars(f, thumbs_dir)
            else:
                stem = f.stem
                f.unlink(missing_ok=True)
                (f.parent / f"{stem}.json").unlink(missing_ok=True)
                if thumbs_dir.exists():
                    (thumbs_dir / f"exp_{stem}.jpg").unlink(missing_ok=True)
                    (thumbs_dir / f"cover_{stem}.jpg").unlink(missing_ok=True)
            usage = shutil.disk_usage(base_dir)
            if (usage.used / max(1, usage.total)) < 0.68 and (usage.free / (1024 ** 3)) >= 6.0:
                break
    except Exception:
        pass


def _start_session_cleanup_daemon() -> None:
    def _cleaner() -> None:
        while True:
            time.sleep(90)
            now = time.time()
            idle_cutoff = now - 600        # 10 min sin uso o sesión abandonada
            abandoned_cutoff = now - 3600  # 1 hora sesión totalmente abandonada
            with JOBS_LOCK:
                active_sids = {j.get("sid") for j in JOBS.values() if j.get("status") == "running"}
                stale_jobs = [
                    jid
                    for jid, j in JOBS.items()
                    if j.get("status") in ("done", "error") and float(j.get("created_at", now)) < abandoned_cutoff
                ]
                for jid in stale_jobs:
                    JOBS.pop(jid, None)
            with _RATE_LOCK:
                ip_cutoff = now - 650.0
                for d in (_IP_HITS, _IP_HEAVY_HITS, _IP_CHUNK_HITS, _NEW_SID_HITS):
                    stale_ips = []
                    for ip, ts_list in d.items():
                        kept = [t for t in ts_list if t >= ip_cutoff]
                        if kept:
                            d[ip] = kept
                        else:
                            stale_ips.append(ip)
                    for ip in stale_ips:
                        d.pop(ip, None)
            try:
                for p in SESSIONS_DIR.iterdir():
                    if not p.is_dir():
                        continue
                    if p.name in active_sids:
                        continue
                    marker = p / ".last_seen"
                    last_seen = marker.stat().st_mtime if marker.exists() else p.stat().st_mtime
                    if last_seen < abandoned_cutoff:
                        shutil.rmtree(p, ignore_errors=True)
                        continue
                    src_dir = p / "sources"
                    thumbs_dir = p / "thumbs"
                    if src_dir.exists():
                        session_abandoned = last_seen < idle_cutoff
                        for f in list(src_dir.iterdir()):
                            if not f.is_file():
                                continue
                            try:
                                unused_10m = f.stat().st_mtime < idle_cutoff
                            except OSError:
                                continue
                            if f.name.startswith(".part_") and unused_10m:
                                f.unlink(missing_ok=True)
                            elif session_abandoned or unused_10m:
                                _purge_source_with_sidecars(f, thumbs_dir)
                _enforce_disk_headroom()
            except Exception:
                pass

    threading.Thread(target=_cleaner, daemon=True).start()


if PUBLIC_SESSIONS:
    _start_session_cleanup_daemon()

app = FastAPI(title="GTA 6 Clipper Studio", version="1.2.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _get_client_ip(request: Request) -> str:
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        return xff.split(",")[0].strip()[:64] or "unknown"
    xri = (request.headers.get("x-real-ip") or "").strip()
    if xri:
        return xri[:64]
    return (request.client.host if request.client else "unknown")[:64]


def _sliding_window_allow(store: Dict[str, List[float]], key: str, max_hits: int, window_sec: float) -> bool:
    now = time.time()
    cutoff = now - window_sec
    with _RATE_LOCK:
        # Opportunistic pruning if map grows large under distributed scan
        if len(store) > 4000:
            stale = [k for k, v in store.items() if not v or v[-1] < cutoff]
            for k in stale:
                store.pop(k, None)
        arr = [t for t in store.get(key, ()) if t >= cutoff]
        if len(arr) >= max_hits:
            store[key] = arr
            return False
        arr.append(now)
        store[key] = arr
        return True


def _get_session_quota(ws: SessionPaths) -> Dict[str, Any]:
    used = 0
    for d in (ws.sources_dir, ws.exports_dir):
        if not d.exists():
            continue
        for f in d.iterdir():
            if not f.is_file():
                continue
            if f.name.startswith((".part_", ".rendering_")):
                continue
            try:
                used += f.stat().st_size
            except OSError:
                continue
    limit_b = MAX_USER_QUOTA_BYTES
    pct = min(100.0, round((used / max(1, limit_b)) * 100.0, 1))
    return {
        "used_bytes": used,
        "limit_bytes": limit_b,
        "used_mb": round(used / (1024 * 1024), 1),
        "limit_mb": int(limit_b / (1024 * 1024)),
        "used_pct": pct,
        "exceeded": used >= limit_b,
    }


def _assert_user_quota(ws: SessionPaths, extra_bytes: int = 0) -> None:
    q = _get_session_quota(ws)
    used = int(q["used_bytes"])
    if extra_bytes > 0:
        if used + extra_bytes > MAX_USER_QUOTA_BYTES:
            raise HTTPException(status_code=413, detail=_QUOTA_EXCEEDED_MSG)
    elif used >= MAX_USER_QUOTA_BYTES:
        raise HTTPException(status_code=413, detail=_QUOTA_EXCEEDED_MSG)


def _get_server_health() -> Dict[str, Any]:
    with JOBS_LOCK:
        busy_jobs = sum(1 for j in JOBS.values() if j.get("status") == "running")
    try:
        load_1m = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
    except OSError:
        load_1m = 0.0
    cpus = max(1, os.cpu_count() or 1)
    load_ratio = load_1m / cpus

    mem_used_pct = 0.0
    try:
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            vals: Dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0].endswith(":"):
                    vals[parts[0][:-1]] = int(parts[1])
            mt = vals.get("MemTotal", 0)
            ma = vals.get("MemAvailable", 0)
            if mt > 0:
                mem_used_pct = round(((mt - ma) / mt) * 100.0, 1)
    except Exception:
        pass

    try:
        usage = shutil.disk_usage(BASE_DIR)
        disk_used_pct = round((usage.used / max(1, usage.total)) * 100.0, 1)
        free_gb = round(usage.free / (1024 ** 3), 2)
    except Exception:
        disk_used_pct = 0.0
        free_gb = 10.0

    overloaded = busy_jobs >= 4 or mem_used_pct >= 94.0 or disk_used_pct >= 88.0 or free_gb < 2.5
    saturated = overloaded or busy_jobs >= 2 or load_ratio >= 0.9 or mem_used_pct >= 86.0 or disk_used_pct >= 80.0 or free_gb < 4.5

    msg = ""
    if overloaded:
        msg = f"🚨 Servidor saturado ahora mismo ({busy_jobs} procesos pesados activos, RAM {mem_used_pct:.0f}%, disco {disk_used_pct:.0f}%). Espera 1–2 minutos antes de crear más clips."
    elif saturated:
        msg = f"⏳ Servidor con alta carga ({busy_jobs} en cola, RAM {mem_used_pct:.0f}%). Tu clip puede tardar un poco más de lo normal."

    return {
        "busy_jobs": busy_jobs,
        "load_ratio": round(load_ratio, 2),
        "mem_used_pct": mem_used_pct,
        "disk_used_pct": disk_used_pct,
        "free_gb": free_gb,
        "saturated": saturated,
        "overloaded": overloaded,
        "message": msg,
    }


def _assert_server_and_user_capacity(ws: SessionPaths, extra_bytes: int = 0) -> None:
    _assert_user_quota(ws, extra_bytes=extra_bytes)
    health = _get_server_health()
    if health["overloaded"]:
        raise HTTPException(
            status_code=503,
            detail=health["message"] or "🚨 El servidor está saturado ahora mismo. Espera 1–2 minutos e inténtalo de nuevo.",
        )
    with JOBS_LOCK:
        user_running = sum(1 for j in JOBS.values() if j.get("status") == "running" and j.get("sid") == ws.sid)
    if user_running >= 2:
        raise HTTPException(
            status_code=429,
            detail="⏳ Ya tienes 2 procesos activos al mismo tiempo. Espera a que terminen antes de lanzar otro.",
        )


@app.middleware("http")
async def session_isolation_middleware(request: Request, call_next):
    path = request.url.path or "/"
    if path == "/api/health":
        return await call_next(request)
    client_ip = _get_client_ip(request)
    ua = (request.headers.get("user-agent") or "").strip()

    # Anti-bot / anti-DDoS guards on API routes in public mode
    if PUBLIC_SESSIONS and path.startswith("/api/"):
        if len(ua) < 4:
            return JSONResponse({"detail": "Acceso bloqueado (protección anti-bot)."}, status_code=403)
        if path.startswith(("/api/upload/chunk", "/api/upload")):
            if not _sliding_window_allow(_IP_CHUNK_HITS, client_ip, max_hits=130, window_sec=60.0):
                return JSONResponse(
                    {"detail": "🚦 Demasiadas subidas seguidas desde tu conexión. Espera unos segundos."},
                    status_code=429,
                    headers={"Retry-After": "15"},
                )
        elif path in {
            "/api/magic-clip",
            "/api/render",
            "/api/youtube/download",
            "/api/streams/capture",
            "/api/clips/discover",
        } or "/detect-" in path or "/analyze-smart" in path or "/transcribe-range" in path:
            if not _sliding_window_allow(_IP_HEAVY_HITS, client_ip, max_hits=10, window_sec=60.0):
                return JSONResponse(
                    {"detail": "🚦 Demasiadas peticiones seguidas (protección anti-DDoS / anti-bots). Espera 30 segundos e inténtalo de nuevo."},
                    status_code=429,
                    headers={"Retry-After": "30"},
                )
        elif not _sliding_window_allow(_IP_HITS, client_ip, max_hits=220, window_sec=60.0):
            return JSONResponse(
                {"detail": "🚦 Límite de peticiones alcanzado. Espera unos segundos."},
                status_code=429,
                headers={"Retry-After": "20"},
            )

    ws_sid = "local"
    valid_sid = True
    token = None
    ip_token = _CURRENT_CLIENT_IP.set(client_ip)
    if PUBLIC_SESSIONS:
        raw_sid = (request.cookies.get("vice_sid") or "").strip()
        valid_sid = bool(re.fullmatch(r"[a-f0-9]{16,32}", raw_sid))
        if not valid_sid and path.startswith("/api/"):
            if not _sliding_window_allow(_NEW_SID_HITS, client_ip, max_hits=12, window_sec=600.0):
                _CURRENT_CLIENT_IP.reset(ip_token)
                return JSONResponse(
                    {"detail": "🚦 Demasiadas sesiones nuevas desde esta IP (protección anti-bots). Recarga manteniendo cookies habilitadas."},
                    status_code=429,
                    headers={"Retry-After": "60"},
                )
        ws_sid = raw_sid if valid_sid else uuid.uuid4().hex[:20]
        ws = _make_session_ws(ws_sid)
        token = _CURRENT_WS.set(ws)
    _record_visitor(ws_sid, client_ip, path, ua)
    try:
        response = await call_next(request)
    finally:
        if token is not None:
            _CURRENT_WS.reset(token)
        _CURRENT_CLIENT_IP.reset(ip_token)

    is_https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"
    if PUBLIC_SESSIONS and not valid_sid:
        response.set_cookie(
            key="vice_sid",
            value=ws_sid,
            max_age=86400 * 7,
            httponly=True,
            samesite="lax",
            secure=is_https,
            path="/",
        )
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    return response


async def _save_upload_limited(file: UploadFile, dest: Path, max_bytes: int) -> int:
    total = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Archivo demasiado grande (máx {max_bytes // (1024 * 1024) or 1} MB).",
                    )
                out.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    return total


async def _read_upload_limited(file: UploadFile, max_bytes: int) -> bytes:
    buf = bytearray()
    while True:
        chunk = await file.read(65536)
        if not chunk:
            break
        if len(buf) + len(chunk) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Archivo demasiado grande (máx {max_bytes // (1024 * 1024) or 1} MB).",
            )
        buf.extend(chunk)
    return bytes(buf)


def _safe_filename(name: str) -> str:
    clean = Path(name).name
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", clean).strip("._")
    return clean or f"media_{uuid.uuid4().hex[:6]}.mp4"


def _resolve_in_dir(directory: Path, filename: str) -> Path:
    candidate = (directory / Path(filename).name).resolve()
    if candidate.parent != directory.resolve():
        raise HTTPException(status_code=400, detail="Ruta inválida")
    if not candidate.exists():
        raise HTTPException(status_code=404, detail="Archivo no encontrado")
    return candidate


def _resolve_music_file(ws: SessionPaths, filename: str) -> Path:
    clean = Path(filename).name
    for d in (ws.music_dir, MUSIC_DIR):
        candidate = (d / clean).resolve()
        if candidate.parent == d.resolve() and candidate.exists():
            return candidate
    raise HTTPException(status_code=404, detail="Canción no encontrada")


def _resolve_source_or_export(ws: SessionPaths, filename: str) -> Path:
    clean = Path(filename).name
    for d in (ws.sources_dir, ws.exports_dir):
        candidate = (d / clean).resolve()
        if candidate.parent == d.resolve() and candidate.exists() and not clean.startswith("."):
            return candidate
    raise HTTPException(status_code=404, detail="Archivo no encontrado")


def _ensure_thumb(video_path: Path, prefix: str, thumbs_dir: Optional[Path] = None) -> str:
    td = thumbs_dir or _get_ws().thumbs_dir
    thumb_name = f"{prefix}_{video_path.stem}.jpg"
    thumb_path = td / thumb_name
    if not thumb_path.exists():
        generate_thumbnail(video_path, thumb_path, at_sec=1.5)
    return f"/media/thumb/{thumb_name}" if thumb_path.exists() else ""


def _create_job(job_type: str, label: str, sid: Optional[str] = None, est_total_sec: float = 40.0) -> str:
    job_id = uuid.uuid4().hex[:12]
    job_sid = sid or _get_ws().sid
    now = time.time()
    with JOBS_LOCK:
        stale = [k for k, v in JOBS.items() if now - float(v.get("created_at", now)) > 7200]
        for k in stale:
            JOBS.pop(k, None)
        if PUBLIC_SESSIONS:
            active_for_sid = sum(1 for v in JOBS.values() if v.get("sid") == job_sid and v.get("status") == "running")
            if active_for_sid >= 2:
                raise HTTPException(status_code=429, detail="Ya tienes 2 tareas activas en proceso. Espera a que terminen.")
        JOBS[job_id] = {
            "id": job_id,
            "sid": job_sid,
            "type": job_type,
            "label": label,
            "status": "running",
            "cancelled": False,
            "progress": 2.0,
            "message": "Iniciando...",
            "result": None,
            "error": None,
            "created_at": now,
            "est_total_sec": float(est_total_sec),
        }
    return job_id


class _JobCancelledError(Exception):
    """Internal signal raised when a user cancels an active job."""


def _is_job_cancelled(job_id: str) -> bool:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        return bool(job and (job.get("cancelled") or job.get("status") == "cancelled"))


def _check_job_active(job_id: str) -> None:
    if _is_job_cancelled(job_id):
        raise _JobCancelledError("Edición cancelada por el usuario.")


def _update_job(job_id: str, **fields: Any) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        if job.get("cancelled") and fields.get("status") != "cancelled":
            return
        job.update(fields)


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=200)
    limit: int = Field(8, ge=1, le=15)


class DownloadRequest(BaseModel):
    url: str = Field(..., min_length=5, max_length=500)
    title: Optional[str] = None
    quality: str = "1080"


class SubtitleLine(BaseModel):
    start: float
    end: float
    text: str


class ClipRenderSpec(BaseModel):
    source_filename: str
    secondary_filename: Optional[str] = None
    clip_name: Optional[str] = None
    start: float = 0.0
    end: float = 15.0
    framing: str = "blur_center"
    cam_x: float = 0.015
    cam_y: float = 0.66
    cam_w: float = 0.26
    cam_h: float = 0.32
    cam_pos: str = "top"
    pan_x: float = 0.5
    brightness: float = 0.0
    contrast: float = 1.0
    saturation: float = 1.0
    speed: float = 1.0
    fps: int = 30
    orig_volume: float = 1.0
    music_filename: Optional[str] = None
    music_volume: float = 0.35
    hook_text: str = ""
    hook_color: str = "#FFFFFF"
    hook_bg: bool = True
    hook_size: int = 56
    watermark: str = ""
    watermark_size: int = 32
    sub_color: str = "#FFE600"
    sub_size: int = 96
    sub_style: str = "outline"
    streamer_name: str = ""
    subtitles: List[SubtitleLine] = []


class BatchRenderRequest(BaseModel):
    clips: List[ClipRenderSpec] = Field(..., max_length=6)


class MagicClipRequest(BaseModel):
    url: Optional[str] = None
    source_filename: Optional[str] = None
    title_hint: Optional[str] = None
    num_clips: int = Field(2, ge=1, le=10)
    vod_start_min: Optional[float] = Field(None, ge=0.0)
    vod_end_min: Optional[float] = Field(None, ge=0.0)
    watermark: str = "@ViceClipsrs"
    streamer_name: str = ""
    title_style: str = "viral"
    music_mode: str = "auto_smart"
    music_filename: str = ""
    music_volume: float = Field(0.16, ge=0.0, le=0.8)
    clip_duration_sec: int = Field(24, ge=12, le=58)
    cam_mode: str = "auto_bottom"
    subtitles_enabled: bool = True
    subtitles_mode: str = "auto"
    is_gta6: bool = False
    sub_size: int = Field(96, ge=48, le=145)
    hook_size: int = Field(58, ge=0, le=96)
    watermark_size: int = Field(32, ge=0, le=56)


class ClipDiscoverRequest(BaseModel):
    platform: str = "kick"
    channel: str = ""
    time_range: str = "week"
    content_type: str = "clips"
    limit: int = Field(12, ge=1, le=20)


class CaptionRequest(BaseModel):
    topic: str = "GTA 6"
    category: str = "secretos"
    platform: str = "tiktok"
    hook_text: str = ""


class AutopilotConfigUpdate(BaseModel):
    queries: Optional[List[str]] = None
    streams: Optional[List[str]] = None
    stream_capture_sec: Optional[int] = None
    max_videos_per_run: Optional[int] = None
    clips_per_video: Optional[int] = None
    parallel_workers: Optional[int] = None
    max_video_duration_sec: Optional[int] = None
    clip_duration_sec: Optional[int] = None
    framing: Optional[str] = None
    auto_detect_cam: Optional[bool] = None
    cam_pos: Optional[str] = None
    skip_age_restricted: Optional[bool] = None
    secondary_filename: Optional[str] = None
    watermark: Optional[str] = None
    custom_hook: Optional[str] = None
    music_filename: Optional[str] = None
    music_volume: Optional[float] = None
    gemini_api_key: Optional[str] = None
    auto_upload_youtube: Optional[bool] = None
    youtube_privacy: Optional[str] = None
    webhook_url: Optional[str] = None
    schedule_enabled: Optional[bool] = None
    schedule_interval_minutes: Optional[int] = None


class MultiStreamCaptureRequest(BaseModel):
    urls: List[str] = Field(..., min_length=1, max_length=20)
    duration_sec: int = Field(45, ge=10, le=300)


class YoutubeExportUploadRequest(BaseModel):
    title: str = "Momento épico de GTA 6"
    description: str = "#GTA6 #GTAVI #Shorts #ViceCity"
    privacy: str = "private"


@app.get("/", response_class=HTMLResponse)
def serve_home() -> HTMLResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        return HTMLResponse("<h1>GTA 6 Clipper Studio</h1><p>Frontend no encontrado.</p>", status_code=404)
    return HTMLResponse(index_file.read_text(encoding="utf-8"))


@app.get("/favicon.ico")
def serve_favicon():
    ico_svg = STATIC_DIR / "favicon.svg"
    if ico_svg.exists():
        return FileResponse(ico_svg, media_type="image/svg+xml")
    ico_png = STATIC_DIR / "icon-192.png"
    if ico_png.exists():
        return FileResponse(ico_png, media_type="image/png")
    return Response(status_code=404)


@app.get("/site.webmanifest")
def serve_manifest():
    mf = STATIC_DIR / "site.webmanifest"
    if mf.exists():
        return FileResponse(mf, media_type="application/manifest+json")
    return Response(status_code=404)


@app.get("/robots.txt")
def serve_robots(request: Request) -> Response:
    base = str(request.base_url).rstrip("/")
    body = f"User-agent: *\nAllow: /\nSitemap: {base}/sitemap.xml\n"
    return Response(content=body, media_type="text/plain; charset=utf-8")


@app.get("/sitemap.xml")
def serve_sitemap(request: Request) -> Response:
    base = str(request.base_url).rstrip("/")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url><loc>{base}/</loc><changefreq>daily</changefreq><priority>1.0</priority></url>\n"
        "</urlset>\n"
    )
    return Response(content=xml, media_type="application/xml; charset=utf-8")


@app.get("/api/health")
def health() -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "ok": True,
        "maintenance": _is_maintenance_active(),
        "public_sessions": PUBLIC_SESSIONS,
    }
    if not PUBLIC_SESSIONS:
        ws = _get_ws()
        payload["ffmpeg"] = get_ffmpeg_exe()
        payload["exports_dir"] = str(ws.exports_dir)
    return payload


@app.get("/api/library")
def get_library() -> Dict[str, Any]:
    ws = _get_ws()
    sources = []
    for p in sorted(ws.sources_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.is_file() and p.suffix.lower() in VIDEO_EXTS:
            info = probe_video(p)
            sources.append(
                {
                    "filename": p.name,
                    "url": f"/media/source/{p.name}",
                    "thumbnail": _ensure_thumb(p, "src", ws.thumbs_dir),
                    "mtime": p.stat().st_mtime,
                    **info,
                }
            )

    exports = []
    for p in sorted(ws.exports_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in VIDEO_EXTS:
            info = probe_video(p)
            meta_file = ws.exports_dir / f"{p.stem}.json"
            meta: Dict[str, Any] = {}
            if meta_file.exists():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except Exception:
                    meta = {}
            cover_name = f"cover_{p.stem}.jpg"
            cover_path = ws.thumbs_dir / cover_name
            exports.append(
                {
                    "filename": p.name,
                    "url": f"/media/export/{p.name}",
                    "thumbnail": _ensure_thumb(p, "exp", ws.thumbs_dir),
                    "cover_url": f"/media/cover/{cover_name}" if cover_path.exists() else "",
                    "cover_filename": cover_name if cover_path.exists() else "",
                    "title": meta.get("title", p.stem),
                    "description": meta.get("description", ""),
                    "hashtags": meta.get("hashtags", "#GTA6 #GTAVI #Shorts #ViceCity"),
                    "streamer_name": meta.get("streamer_name", ""),
                    "thumb_headline": meta.get("thumb_headline", ""),
                    "source_filename": meta.get("source_filename", ""),
                    "start": meta.get("start"),
                    "end": meta.get("end"),
                    "edit_settings": meta.get("edit_settings", {}),
                    "mtime": p.stat().st_mtime,
                    **({} if PUBLIC_SESSIONS else {"path": str(p)}),
                    **info,
                }
            )

    ensure_nocopy_viral_beat(MUSIC_DIR)
    seen_music = set()
    music = []
    for d, is_custom in ((ws.music_dir, True), (MUSIC_DIR, False)):
        if not d.exists():
            continue
        for p in sorted(d.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file() and p.suffix.lower() in AUDIO_EXTS and p.name not in seen_music:
                seen_music.add(p.name)
                music.append(
                    {
                        "filename": p.name,
                        "url": f"/media/music/{p.name}",
                        "size_bytes": p.stat().st_size,
                        "custom": is_custom,
                    }
                )

    return {
        "sources": sources,
        "exports": exports,
        "music": music,
        "quota": _get_session_quota(ws),
        "server_health": _get_server_health(),
        "exports_dir": "session" if PUBLIC_SESSIONS else str(ws.exports_dir),
    }


@app.post("/api/upload")
async def upload_video(file: UploadFile = File(...)) -> Dict[str, Any]:
    _enforce_disk_headroom()
    ws = _get_ws()
    _assert_user_quota(ws)
    if not file.filename:
        raise HTTPException(status_code=400, detail="Nombre de archivo vacío")
    ext = Path(file.filename).suffix.lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(status_code=400, detail=f"Formato no soportado ({ext}). Usa MP4, MOV, MKV o WEBM.")

    safe = _safe_filename(file.filename)
    stem = Path(safe).stem
    dest = ws.sources_dir / f"{stem}_{uuid.uuid4().hex[:5]}{ext}"
    max_remaining = max(1, MAX_USER_QUOTA_BYTES - int(_get_session_quota(ws)["used_bytes"]))
    await _save_upload_limited(file, dest, min(MAX_VIDEO_UPLOAD_BYTES, max_remaining))

    dest = ensure_browser_h264(dest)
    info = probe_video(dest)
    thumb = _ensure_thumb(dest, "src", ws.thumbs_dir)
    return {
        "filename": dest.name,
        "url": f"/media/source/{dest.name}",
        "thumbnail": thumb,
        "quota": _get_session_quota(ws),
        **info,
    }


@app.post("/api/upload/chunk")
async def upload_video_chunk(
    upload_id: str = Form(...),
    chunk_index: int = Form(...),
    total_chunks: int = Form(...),
    orig_filename: str = Form(...),
    chunk: UploadFile = File(...),
) -> Dict[str, Any]:
    """Resilient chunked video upload (5 MB pieces) to avoid HTTP 502 reverse-proxy timeouts."""
    if not re.fullmatch(r"[a-f0-9]{12,32}", upload_id.strip()):
        raise HTTPException(status_code=400, detail="ID de subida inválido")
    if total_chunks < 1 or total_chunks > 220 or chunk_index < 0 or chunk_index >= total_chunks:
        raise HTTPException(status_code=400, detail="Índice de bloque inválido")

    ext = Path(orig_filename).suffix.lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(status_code=400, detail=f"Formato no soportado ({ext}). Usa MP4, MOV, MKV o WEBM.")

    ws = _get_ws()
    if chunk_index == 0:
        _enforce_disk_headroom()
        _assert_user_quota(ws)

    part_path = (ws.sources_dir / f".part_{upload_id}").resolve()
    if part_path.parent != ws.sources_dir.resolve():
        raise HTTPException(status_code=400, detail="Ruta inválida")

    data = await _read_upload_limited(chunk, MAX_CHUNK_BYTES)
    mode = "wb" if chunk_index == 0 else "ab"
    if chunk_index > 0 and not part_path.exists():
        raise HTTPException(status_code=400, detail="La subida anterior expiró o se interrumpió; vuelve a subir el video.")
    existing_size = part_path.stat().st_size if (chunk_index > 0 and part_path.exists()) else 0
    used_other = int(_get_session_quota(ws)["used_bytes"])
    if existing_size + len(data) > MAX_VIDEO_UPLOAD_BYTES or (used_other + existing_size + len(data)) > MAX_USER_QUOTA_BYTES:
        part_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=413,
            detail=_QUOTA_EXCEEDED_MSG,
        )

    with part_path.open(mode) as out:
        out.write(data)
    _touch_file(part_path)

    if chunk_index < total_chunks - 1:
        return {"partial": True, "chunk_index": chunk_index, "received_bytes": existing_size + len(data)}

    safe = _safe_filename(orig_filename)
    stem = Path(safe).stem
    dest = ws.sources_dir / f"{stem}_{uuid.uuid4().hex[:5]}{ext}"
    part_path.replace(dest)
    dest = ensure_browser_h264(dest)
    _touch_file(dest)

    info = probe_video(dest)
    thumb = _ensure_thumb(dest, "src", ws.thumbs_dir)
    return {
        "filename": dest.name,
        "url": f"/media/source/{dest.name}",
        "thumbnail": thumb,
        "quota": _get_session_quota(ws),
        **info,
    }


@app.post("/api/music/upload")
async def upload_music(file: UploadFile = File(...)) -> Dict[str, Any]:
    ws = _get_ws()
    if not file.filename:
        raise HTTPException(status_code=400, detail="Nombre de archivo vacío")
    ext = Path(file.filename).suffix.lower()
    if ext not in AUDIO_EXTS:
        raise HTTPException(status_code=400, detail=f"Audio no soportado ({ext}). Usa MP3, WAV o M4A.")

    safe = _safe_filename(file.filename)
    stem = Path(safe).stem
    target_dir = ws.music_dir if PUBLIC_SESSIONS else MUSIC_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / f"{stem}_{uuid.uuid4().hex[:4]}{ext}"
    await _save_upload_limited(file, dest, MAX_AUDIO_UPLOAD_BYTES)
    return {"filename": dest.name, "url": f"/media/music/{dest.name}"}


@app.post("/api/youtube/search")
def youtube_search(req: SearchRequest) -> Dict[str, Any]:
    try:
        cfg = AUTOPILOT.load_config()
        skip_18 = bool(cfg.get("skip_age_restricted", True))
        items = search_youtube(BASE_DIR, req.query, limit=req.limit, skip_age_restricted=skip_18)
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"No se pudo buscar en YouTube: {exc}")


@app.get("/api/showcase")
def get_showcase_examples() -> Dict[str, Any]:
    """Return pre-edited 1080x1920 9:16 Showcase Shorts stored on the server."""
    items: List[Dict[str, Any]] = []
    if SHOWCASE_DIR.exists():
        for p in sorted(SHOWCASE_DIR.iterdir(), key=lambda x: x.stat().st_mtime):
            if not p.is_file() or p.suffix.lower() != ".mp4" or p.name.startswith("."):
                continue
            meta_file = SHOWCASE_DIR / f"{p.stem}.json"
            meta: Dict[str, Any] = {}
            if meta_file.exists():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except Exception:
                    meta = {}
            cover_name = f"cover_{p.stem}.jpg"
            cover_path = SHOWCASE_DIR / cover_name
            items.append(
                {
                    "filename": p.name,
                    "url": f"/media/showcase/{p.name}",
                    "cover_url": f"/media/showcase/{cover_name}" if cover_path.exists() else "",
                    "title": meta.get("title") or p.stem,
                    "streamer_name": meta.get("streamer_name") or "",
                    "platform": meta.get("platform") or "twitch",
                    "duration": float(meta.get("duration") or 0),
                    "description": meta.get("description") or "",
                }
            )
    return {"items": items}


@app.get("/api/clips/featured")
def get_featured_clips() -> Dict[str, Any]:
    now = time.time()
    cached_items = _FEATURED_CACHE.get("items") or []
    if cached_items and (now - float(_FEATURED_CACHE.get("ts") or 0.0)) < 900.0:
        return {"items": cached_items, "cached": True}
    items = fetch_featured_viral_clips(BASE_DIR, limit=12)
    if items:
        _FEATURED_CACHE["ts"] = now
        _FEATURED_CACHE["items"] = items
    return {"items": items, "cached": False}


@app.post("/api/clips/discover")
def discover_clips(req: ClipDiscoverRequest) -> Dict[str, Any]:
    plat = (req.platform or "kick").strip().lower()
    ch = (req.channel or "").strip().lower()
    tr = (req.time_range or "week").strip().lower()
    ctype = (req.content_type or "clips").strip().lower()
    lim = max(1, min(20, int(req.limit or 12)))
    cache_key = f"{plat}:{ctype}:{ch}:{tr}:{lim}"
    now = time.time()
    cached = _DISCOVER_CACHE.get(cache_key)
    if cached and (now - cached[0]) < 60.0:
        return {"items": cached[1], "platform": plat, "cached": True}

    try:
        if ctype == "live":
            items = fetch_kick_live_streams(channel=ch, limit=lim)
        elif ctype == "vods":
            if plat == "twitch":
                items = fetch_twitch_vods(BASE_DIR, channel=ch, limit=lim)
            else:
                items = fetch_kick_videos(channel=ch, limit=lim)
        elif plat == "twitch":
            items = fetch_twitch_clips(BASE_DIR, channel=ch, time_range=tr, limit=lim)
        else:
            items = fetch_kick_clips(channel=ch, time_range=tr, limit=lim)
        if len(_DISCOVER_CACHE) > 250:
            _DISCOVER_CACHE.clear()
        _DISCOVER_CACHE[cache_key] = (now, items)
        return {"items": items, "platform": plat, "cached": False}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"No se pudieron cargar los clips de {plat}: {exc}")


@app.get("/api/kick/live-status")
def kick_channel_live_status(url: str = "") -> Dict[str, Any]:
    """Return live stream status & aired duration for a pasted Kick channel URL."""
    slug = extract_kick_channel_slug(url)
    if not slug:
        return {"is_kick_channel": False}
    cache_key = f"kick_live_status:{slug}"
    now = time.time()
    cached = _DISCOVER_CACHE.get(cache_key)
    if cached and (now - cached[0]) < 20.0:
        return cached[1]
    try:
        info = resolve_kick_channel_live(slug, include_duration=True)
        payload = {
            "is_kick_channel": True,
            "channel": slug,
            "is_live": bool(info.get("is_live")),
            "title": str(info.get("title") or ""),
            "viewers": int(info.get("viewers") or 0),
            "category": str(info.get("category") or ""),
            "aired_duration_sec": float(info.get("aired_duration_sec") or 0.0),
            "latest_vod_dur": float(info.get("latest_vod_dur") or 0.0),
            "has_live_m3u8": bool(info.get("live_vod_m3u8")),
            "has_playback": bool(info.get("playback_url")),
            "has_latest_vod": bool(info.get("latest_vod_m3u8")),
        }
        _DISCOVER_CACHE[cache_key] = (now, payload)
        return payload
    except Exception as exc:
        return {"is_kick_channel": True, "channel": slug, "is_live": False, "error": str(exc)}


@app.post("/api/youtube/download")
def youtube_download(req: DownloadRequest) -> Dict[str, Any]:
    ws = _get_ws()
    _assert_server_and_user_capacity(ws)
    try:
        safe_url = validate_public_http_url(req.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if PUBLIC_SESSIONS and is_youtube_url(safe_url):
        raise HTTPException(status_code=400, detail=_YOUTUBE_PUBLIC_DISABLED_MSG)
    label = req.title or safe_url
    job_id = _create_job("download", f"Descargando: {label[:60]}", sid=ws.sid)

    def _worker() -> None:
        with _HEAVY_JOB_SEM:
            try:
                is_audio = (req.quality or "").lower() == "audio"
                target_dir = MUSIC_DIR if (is_audio and not PUBLIC_SESSIONS) else ws.sources_dir
                rem_bytes = MAX_USER_QUOTA_BYTES - int(_get_session_quota(ws)["used_bytes"])
                max_dl_mb = max(50, rem_bytes // (1024 * 1024)) if PUBLIC_SESSIONS else 2000
                saved = download_video_url(
                    BASE_DIR,
                    safe_url,
                    target_dir,
                    progress_cb=lambda pct, msg: _update_job(job_id, progress=pct, message=msg),
                    quality=req.quality,
                    cookies_file=ws.cookies_file,
                    title_hint=req.title or None,
                    max_filesize_mb=max_dl_mb,
                )
                if PUBLIC_SESSIONS and int(_get_session_quota(ws)["used_bytes"]) > MAX_USER_QUOTA_BYTES:
                    _purge_source_with_sidecars(saved, ws.thumbs_dir)
                    raise RuntimeError(_QUOTA_EXCEEDED_MSG)
                if is_audio:
                    dl_url = f"/media/source/{saved.name}?download=1" if PUBLIC_SESSIONS else f"/media/music/{saved.name}?download=1"
                    _update_job(
                        job_id,
                        status="done",
                        progress=100.0,
                        message="Audio MP3 listo para descargar",
                        result={
                            "filename": saved.name,
                            "url": f"/media/source/{saved.name}" if PUBLIC_SESSIONS else f"/media/music/{saved.name}",
                            "download_url": dl_url,
                            "is_audio": True,
                            "size_bytes": saved.stat().st_size,
                        },
                    )
                    return
                info = probe_video(saved)
                thumb = _ensure_thumb(saved, "src", ws.thumbs_dir)
                _update_job(
                    job_id,
                    status="done",
                    progress=100.0,
                    message="Video descargado y listo",
                    result={
                        "filename": saved.name,
                        "url": f"/media/source/{saved.name}",
                        "download_url": f"/media/source/{saved.name}?download=1",
                        "thumbnail": thumb,
                        "is_audio": False,
                        **info,
                    },
                )
            except Exception as exc:
                _update_job(job_id, status="error", error=str(exc), message="Error en la descarga")

    threading.Thread(target=_worker, daemon=True).start()
    return {"job_id": job_id}


@app.post("/api/videos/{filename}/detect-clips")
def detect_clips(filename: str) -> Dict[str, Any]:
    ws = _get_ws()
    video_path = _resolve_in_dir(ws.sources_dir, filename)
    try:
        clips = detect_highlight_clips(video_path, max_clips=6)
        return {"clips": clips}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error analizando escenas: {exc}")


@app.post("/api/videos/{filename}/detect-cam")
def detect_cam_endpoint(filename: str) -> Dict[str, Any]:
    ws = _get_ws()
    video_path = _resolve_in_dir(ws.sources_dir, filename)
    try:
        return detect_streamer_webcam(video_path)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error detectando cámara: {exc}")


@app.post("/api/videos/{filename}/ensure-playable")
def ensure_playable_endpoint(filename: str) -> Dict[str, Any]:
    ws = _get_ws()
    video_path = _resolve_in_dir(ws.sources_dir, filename)
    try:
        out_path = ensure_browser_h264(video_path)
        return {"filename": out_path.name, "url": f"/media/source/{out_path.name}"}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error normalizando video para navegador: {exc}")


@app.post("/api/videos/{filename}/analyze-smart")
def analyze_smart(filename: str) -> Dict[str, Any]:
    ws = _get_ws()
    video_path = _resolve_in_dir(ws.sources_dir, filename)
    cfg = AUTOPILOT.load_config()
    try:
        clips = analyze_video_for_autopilot(
            video_path,
            video_path.stem,
            num_clips=4,
            clip_len=float(cfg.get("clip_duration_sec", 24)),
            gemini_api_key=str(cfg.get("gemini_api_key", "")),
            custom_hook=str(cfg.get("custom_hook", "")),
            faces_dir=ws.faces_dir,
        )
        return {"clips": clips}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error en análisis inteligente: {exc}")


class TranscribeRangeRequest(BaseModel):
    start: float = 0.0
    end: float = 24.0


@app.post("/api/videos/{filename}/transcribe-range")
def transcribe_range_endpoint(filename: str, req: TranscribeRangeRequest) -> Dict[str, Any]:
    ws = _get_ws()
    _assert_server_and_user_capacity(ws)
    video_path = _resolve_source_or_export(ws, filename)
    s = max(0.0, float(req.start))
    e = max(s + 1.0, min(s + 90.0, float(req.end)))
    try:
        prof = analyze_audio_profile(video_path, s, e)
        subs = transcribe_clip_subtitles(video_path, s, e, max_words_per_cue=5, allow_over_music=False)
        return {"subtitles": subs, "music_detected": bool(prof.get("is_music_dominant"))}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error generando subtítulos IA: {exc}")


class CaptureFaceRequest(BaseModel):
    filename: str
    streamer_name: str
    timestamp_sec: float = 10.0


@app.get("/api/faces")
def list_faces() -> Dict[str, Any]:
    ws = _get_ws()
    faces = [
        {"filename": p.name, "name": p.stem.replace("_", " "), "url": f"/media/face/{p.name}"}
        for p in sorted(ws.faces_dir.glob("*.jpg"), key=lambda x: x.stat().st_mtime, reverse=True)
    ]
    return {"faces": faces}


@app.post("/api/faces/upload")
async def upload_face(name: str = Form(...), file: UploadFile = File(...)) -> Dict[str, Any]:
    ws = _get_ws()
    try:
        raw = await _read_upload_limited(file, MAX_IMAGE_UPLOAD_BYTES)
        saved = save_streamer_face_image(ws.faces_dir, name, raw)
        return {"filename": saved.name, "name": saved.stem.replace("_", " "), "url": f"/media/face/{saved.name}"}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/faces/capture")
def capture_face(req: CaptureFaceRequest) -> Dict[str, Any]:
    ws = _get_ws()
    video_path = _resolve_in_dir(ws.sources_dir, req.filename)
    try:
        cam = detect_streamer_webcam(video_path)
        saved = capture_streamer_face_from_video(video_path, req.timestamp_sec, ws.faces_dir, req.streamer_name, cam)
        return {"filename": saved.name, "name": saved.stem.replace("_", " "), "url": f"/media/face/{saved.name}"}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/faces/{filename}")
def delete_face(filename: str) -> Dict[str, Any]:
    target = _resolve_in_dir(_get_ws().faces_dir, filename)
    target.unlink(missing_ok=True)
    return {"deleted": filename}


@app.get("/media/face/{filename}")
def serve_face(filename: str) -> FileResponse:
    return FileResponse(_resolve_in_dir(_get_ws().faces_dir, filename))


@app.get("/api/autopilot/status")
def autopilot_status() -> Dict[str, Any]:
    ws = _get_ws()
    if PUBLIC_SESSIONS:
        yt = get_youtube_status(ws.creds_dir)
        yt.pop("client_secrets_path", None)
        return {
            "running": False,
            "current_step": "Sesión privada lista",
            "active_tasks": [],
            "logs": [],
            "config": {"watermark": "@ViceClipsrs"},
            "processed_count": 0,
            "total_clips_generated": 0,
            "history": [],
            "youtube": yt,
            "quota": _get_session_quota(ws),
            "server_health": _get_server_health(),
        }
    return AUTOPILOT.get_status()


@app.post("/api/autopilot/config")
def autopilot_config(req: AutopilotConfigUpdate) -> Dict[str, Any]:
    if PUBLIC_SESSIONS:
        return {"config": AUTOPILOT.load_config()}
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    cfg = AUTOPILOT.save_config(updates)
    return {"config": cfg}


@app.post("/api/autopilot/run")
def autopilot_run() -> Dict[str, Any]:
    if PUBLIC_SESSIONS:
        raise HTTPException(status_code=400, detail="En modo web público usa '⚡ Modo Rápido' o '2. Editor' para tu sesión privada.")
    started = AUTOPILOT.run_once_async()
    return {"started": started, "message": "Piloto Automático iniciado" if started else "Ya hay un ciclo en ejecución"}


@app.post("/api/autopilot/youtube/client-secrets")
async def upload_yt_client_secrets(file: UploadFile = File(...)) -> Dict[str, Any]:
    if not file.filename or not file.filename.lower().endswith(".json"):
        raise HTTPException(status_code=400, detail="Sube el archivo client_secrets.json de Google Cloud")
    dest = _get_ws().creds_dir / "client_secrets.json"
    raw = await _read_upload_limited(file, MAX_TEXT_UPLOAD_BYTES)
    dest.write_bytes(raw)
    return {"saved": True}


class ManualOAuthRequest(BaseModel):
    client_id: str = Field(..., min_length=10, max_length=250)
    client_secret: str = Field(..., min_length=6, max_length=250)


@app.post("/api/autopilot/youtube/manual-client")
def save_yt_manual_client(req: ManualOAuthRequest) -> Dict[str, Any]:
    save_manual_oauth_client(_get_ws().creds_dir, req.client_id, req.client_secret)
    return {"saved": True}


@app.post("/api/autopilot/youtube/cookies")
async def upload_yt_cookies(file: UploadFile = File(...)) -> Dict[str, Any]:
    if not file.filename or not file.filename.lower().endswith(".txt"):
        raise HTTPException(status_code=400, detail="Sube un archivo cookies.txt válido")
    dest = _get_ws().creds_dir / "cookies.txt"
    raw = await _read_upload_limited(file, MAX_TEXT_UPLOAD_BYTES)
    info = inspect_cookies_txt(raw.decode("utf-8", errors="replace"))
    if not info.get("valid_format"):
        raise HTTPException(status_code=400, detail=str(info.get("reason") or "Archivo cookies.txt inválido"))
    dest.write_text(str(info["normalized"]), encoding="utf-8", newline="\n")
    return {
        "saved": True,
        "has_auth_cookies": bool(info.get("has_auth_cookies")),
        "warning": str(info.get("warning") or ""),
    }


@app.delete("/api/autopilot/youtube/cookies")
def delete_yt_cookies() -> Dict[str, Any]:
    _get_ws().cookies_file.unlink(missing_ok=True)
    return {"deleted": True}


@app.post("/api/autopilot/youtube/authorize")
def authorize_youtube() -> Dict[str, Any]:
    if PUBLIC_SESSIONS:
        raise HTTPException(status_code=400, detail="En la web pública descarga tu Short y súbelo desde YouTube Studio.")
    try:
        return authorize_youtube_local(_get_ws().creds_dir)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class ExportMetadataUpdateRequest(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None


@app.patch("/api/exports/{filename}/metadata")
def update_export_metadata(filename: str, req: ExportMetadataUpdateRequest) -> Dict[str, Any]:
    """Persist user edits to title/description on an already-generated export."""
    ws = _get_ws()
    video_path = _resolve_in_dir(ws.exports_dir, filename)
    meta_file = ws.exports_dir / f"{video_path.stem}.json"
    existing_meta: Dict[str, Any] = {}
    if meta_file.exists():
        try:
            existing_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            existing_meta = {}
    if req.title is not None:
        existing_meta["title"] = req.title.strip()[:200]
    if req.description is not None:
        existing_meta["description"] = req.description.strip()[:2000]
    meta_file.write_text(json.dumps(existing_meta, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"ok": True, "filename": video_path.name, "title": existing_meta.get("title", ""), "description": existing_meta.get("description", "")}


@app.post("/api/exports/{filename}/generate-pack")
def generate_export_pack(filename: str) -> Dict[str, Any]:
    """Generate/regenerate viral streamer+gameplay thumbnail, title, and description for an exported clip."""
    ws = _get_ws()
    video_path = _resolve_in_dir(ws.exports_dir, filename)
    cfg = AUTOPILOT.load_config()
    meta_file = ws.exports_dir / f"{video_path.stem}.json"
    existing_meta: Dict[str, Any] = {}
    if meta_file.exists():
        try:
            existing_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            existing_meta = {}

    streamer_name = str(existing_meta.get("streamer_name") or "")
    if not streamer_name:
        id_match = identify_streamer_face(video_path, ws.faces_dir)
        if id_match:
            streamer_name = id_match["name"]

    smart_meta = generate_smart_clip_metadata(
        streamer_name=streamer_name,
        subtitles=[],
        video_title=existing_meta.get("title") or video_path.stem,
        source_url=existing_meta.get("source_url", ""),
        gemini_api_key=str(cfg.get("gemini_api_key", "")),
    )
    if existing_meta.get("title") and existing_meta.get("description") and existing_meta.get("thumb_headline"):
        title = existing_meta["title"]
        description = existing_meta["description"]
        hashtags = existing_meta.get("hashtags", smart_meta["hashtags"])
        headline = existing_meta["thumb_headline"]
    else:
        title = smart_meta["title"]
        description = smart_meta["description"]
        hashtags = smart_meta["hashtags"]
        headline = smart_meta["thumb_headline"]

    cover_name = f"cover_{video_path.stem}.jpg"
    cover_path = ws.thumbs_dir / cover_name
    src_fn = existing_meta.get("source_filename")
    src_path = (ws.sources_dir / Path(src_fn).name) if src_fn else None
    ts_sec = None
    if existing_meta.get("start") is not None and existing_meta.get("end") is not None:
        ts_sec = (float(existing_meta["start"]) + float(existing_meta["end"])) / 2.0
    cam_box = detect_streamer_webcam(src_path) if (src_path and src_path.exists()) else None
    generate_viral_thumbnail(
        video_path,
        cover_path,
        headline=headline,
        streamer_name=streamer_name,
        cam_box=cam_box,
        faces_dir=ws.faces_dir,
        source_path=src_path,
        timestamp_sec=ts_sec,
    )

    updated = {
        **existing_meta,
        "clip_filename": video_path.name,
        "streamer_name": streamer_name,
        "title": title,
        "thumb_headline": headline,
        "description": description,
        "hashtags": hashtags,
    }
    meta_file.write_text(json.dumps(updated, indent=2, ensure_ascii=False), encoding="utf-8")
    return {**updated, "cover_url": f"/media/cover/{cover_name}", "cover_filename": cover_name}


@app.post("/api/exports/{filename}/reveal")
def reveal_export_in_explorer(filename: str) -> Dict[str, Any]:
    video_path = _resolve_in_dir(_get_ws().exports_dir, filename)
    if os.name == "nt":
        subprocess.Popen(["explorer", "/select,", str(video_path)])
    return {"path": str(video_path)}


@app.post("/api/exports/{filename}/upload-youtube")
def upload_export_youtube(filename: str, req: YoutubeExportUploadRequest) -> Dict[str, Any]:
    ws = _get_ws()
    video_path = _resolve_in_dir(ws.exports_dir, filename)
    cover_path = ws.thumbs_dir / f"cover_{video_path.stem}.jpg"
    try:
        return upload_to_youtube_shorts(
            ws.creds_dir,
            video_path,
            req.title,
            req.description,
            privacy_status=req.privacy,
            thumbnail_path=cover_path if cover_path.exists() else None,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/streams/capture")
def capture_multi_streams(req: MultiStreamCaptureRequest) -> Dict[str, Any]:
    ws = _get_ws()
    _assert_server_and_user_capacity(ws)
    raw_urls = [u.strip() for u in req.urls if u.strip()][:5]
    if not raw_urls:
        raise HTTPException(status_code=400, detail="Ingresa al menos una URL de stream")
    try:
        urls = [validate_public_http_url(u) for u in raw_urls]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if PUBLIC_SESSIONS and any(is_youtube_url(u) for u in urls):
        raise HTTPException(status_code=400, detail=_YOUTUBE_PUBLIC_DISABLED_MSG)
    job_id = _create_job("streams", f"Capturando {len(urls)} stream(s) en paralelo", sid=ws.sid)

    def _worker() -> None:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with _HEAVY_JOB_SEM:
            captured: List[Dict[str, Any]] = []
            errors: List[str] = []
            done_count = 0
            total = len(urls)

            def _cap_one(u: str) -> Dict[str, Any]:
                res = capture_live_stream_chunk(BASE_DIR, u, ws.sources_dir, duration_sec=req.duration_sec, cookies_file=ws.cookies_file)
                p = res["path"]
                info = probe_video(p)
                thumb = _ensure_thumb(p, "src", ws.thumbs_dir)
                return {
                    "filename": p.name,
                    "url": f"/media/source/{p.name}",
                    "thumbnail": thumb,
                    "title": res["title"],
                    **info,
                }

            with ThreadPoolExecutor(max_workers=min(3, total)) as pool:
                futs = {pool.submit(_cap_one, u): u for u in urls}
                for fut in as_completed(futs):
                    done_count += 1
                    try:
                        captured.append(fut.result())
                    except Exception as exc:
                        errors.append(f"{futs[fut]}: {exc}")
                    _update_job(
                        job_id,
                        progress=round((done_count / total) * 100.0, 1),
                        message=f"Streams procesados: {done_count}/{total}",
                    )

            if not captured and errors:
                _update_job(job_id, status="error", error=" | ".join(errors[:3]), message="No se pudo capturar ningún stream")
            else:
                _update_job(
                    job_id,
                    status="done",
                    progress=100.0,
                    message=f"{len(captured)} stream(s) capturados",
                    result={"captured": captured, "errors": errors},
                )

    threading.Thread(target=_worker, daemon=True).start()
    return {"job_id": job_id}


@app.post("/api/render")
def render_clips_batch(req: BatchRenderRequest) -> Dict[str, Any]:
    ws = _get_ws()
    _assert_server_and_user_capacity(ws)
    specs = req.clips
    if not specs:
        raise HTTPException(status_code=400, detail="Cola vacía")
    for spec in specs:
        if spec.end <= spec.start or (spec.end - spec.start) > 65.0:
            raise HTTPException(status_code=400, detail="Cada clip debe durar entre 0.5s y 65s.")
        _resolve_source_or_export(ws, spec.source_filename)
        if spec.secondary_filename:
            _resolve_in_dir(ws.sources_dir, spec.secondary_filename)

    job_id = _create_job("render", f"Exportando {len(specs)} clip(s)", sid=ws.sid, est_total_sec=max(15.0, len(specs) * 20.0))

    def _worker() -> None:
        exported: List[Dict[str, Any]] = []
        total = len(specs)
        with _HEAVY_JOB_SEM:
            try:
                for idx, spec in enumerate(specs):
                    src = _resolve_source_or_export(ws, spec.source_filename)
                    _touch_file(src)
                    sec_p = (
                        _resolve_in_dir(ws.sources_dir, spec.secondary_filename)
                        if spec.secondary_filename
                        else None
                    )
                    music_p = (
                        _resolve_music_file(ws, spec.music_filename)
                        if spec.music_filename
                        else None
                    )
                    base_name = _safe_filename(spec.clip_name or f"short_{Path(src).stem}").rsplit(".", 1)[0]
                    out_name = f"{base_name}_{uuid.uuid4().hex[:5]}.mp4"
                    out_path = ws.exports_dir / out_name
                    tmp_out = ws.exports_dir / f".rendering_{out_name}"

                    def _cb(pct: float, msg: str, i: int = idx) -> None:
                        overall = ((i + (pct / 100.0)) / total) * 100.0
                        _update_job(
                            job_id,
                            progress=round(overall, 1),
                            message=f"[{i + 1}/{total}] {msg}",
                        )

                    cam_box = detect_streamer_webcam(src) if src.exists() else None
                    focus = detect_gameplay_focus(src, spec.start, spec.end, cam_box)
                    if music_p is None and spec.music_volume > 0.005 and not clip_has_continuous_music(src, spec.start, spec.end):
                        music_p = ensure_nocopy_viral_beat(MUSIC_DIR)
                        settings_dict_vol = min(0.14, spec.music_volume)
                    else:
                        settings_dict_vol = spec.music_volume

                    settings_dict = spec.model_dump()
                    settings_dict["fps"] = max(15, min(60, int(spec.fps)))
                    manual_pan = abs(float(spec.pan_x) - 0.5) > 0.02
                    settings_dict["focus_x"] = float(spec.pan_x) if manual_pan else focus.get("focus_x", spec.pan_x)
                    settings_dict["focus_y"] = focus.get("focus_y", 0.5)
                    settings_dict["auto_zoom"] = bool(focus.get("needs_zoom", True)) and not bool(focus.get("heavy_edit", False))
                    settings_dict["zoom_factor"] = float(focus.get("zoom_factor", 1.24))
                    settings_dict["focus_track"] = [] if manual_pan else list(focus.get("track_points") or [])
                    settings_dict["music_volume"] = settings_dict_vol
                    try:
                        render_clip(
                            src,
                            tmp_out,
                            settings_dict,
                            music_path=music_p,
                            secondary_path=sec_p,
                            progress_cb=_cb,
                        )
                        cfg = AUTOPILOT.load_config()
                        id_match = identify_streamer_face(src, ws.faces_dir, cam_box)
                        streamer_name = (spec.streamer_name or "").strip() or (id_match["name"] if id_match else "")
                        subs_list = [s.model_dump() for s in spec.subtitles]
                        smart_meta = generate_smart_clip_metadata(
                            streamer_name=streamer_name,
                            subtitles=subs_list,
                            video_title=spec.hook_text or Path(src).stem,
                            gemini_api_key=str(cfg.get("gemini_api_key", "")),
                            clip_index=idx + 1,
                        )
                        cover_name = f"cover_{out_path.stem}.jpg"
                        cover_path = ws.thumbs_dir / cover_name
                        try:
                            generate_viral_thumbnail(
                                tmp_out,
                                cover_path,
                                headline=smart_meta["thumb_headline"],
                                streamer_name=streamer_name,
                                cam_box=cam_box,
                                faces_dir=ws.faces_dir,
                                source_path=src,
                                timestamp_sec=(spec.start + spec.end) / 2.0,
                            )
                        except Exception:
                            pass
                        meta_payload = {
                            "clip_filename": out_path.name,
                            "source_filename": src.name,
                            "start": spec.start,
                            "end": spec.end,
                            "streamer_name": streamer_name,
                            "has_bg_music_added": music_p is not None,
                            "focus": focus,
                            "edit_settings": {
                                **settings_dict,
                                "music_filename": music_p.name if music_p else "",
                            },
                            **smart_meta,
                            "created_at": time.time(),
                        }
                        (ws.exports_dir / f"{out_path.stem}.json").write_text(
                            json.dumps(meta_payload, indent=2, ensure_ascii=False),
                            encoding="utf-8",
                        )
                        tmp_out.replace(out_path)
                    except Exception:
                        tmp_out.unlink(missing_ok=True)
                        raise
                    info = probe_video(out_path)
                    thumb = _ensure_thumb(out_path, "exp", ws.thumbs_dir)

                    exported.append(
                        {
                            "filename": out_path.name,
                            "url": f"/media/export/{out_path.name}",
                            "thumbnail": thumb,
                            "cover_url": f"/media/cover/{cover_name}" if cover_path.exists() else "",
                            "title": smart_meta["title"],
                            "description": smart_meta["description"],
                            **({} if PUBLIC_SESSIONS else {"path": str(out_path)}),
                            **info,
                        }
                    )

                _update_job(
                    job_id,
                    status="done",
                    progress=100.0,
                    message=f"{len(exported)} clip(s) listos para subir",
                    result={"exports": exported},
                )
            except Exception as exc:
                _update_job(job_id, status="error", error=str(exc), message="Error al renderizar")

    threading.Thread(target=_worker, daemon=True).start()
    return {"job_id": job_id}


@app.post("/api/magic-clip")
def magic_clip(req: MagicClipRequest) -> Dict[str, Any]:
    """One-click beginner pipeline: download/load -> detect cam -> cut best moments -> subtitles+music -> 1080x1920 thumbs."""
    ws = _get_ws()
    _assert_server_and_user_capacity(ws)
    raw_url = (req.url or "").strip()
    raw_src = (req.source_filename or "").strip()
    if not raw_url and not raw_src:
        raise HTTPException(status_code=400, detail="Pega un link o selecciona un video primero")
    if raw_url:
        try:
            raw_url = validate_public_http_url(raw_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if PUBLIC_SESSIONS and is_youtube_url(raw_url):
            raise HTTPException(status_code=400, detail=_YOUTUBE_PUBLIC_DISABLED_MSG)
    if raw_src and not raw_url:
        _resolve_in_dir(ws.sources_dir, raw_src)

    est_sec = max(20.0, req.num_clips * (22.0 + (12.0 if req.subtitles_enabled else 4.0)) + (12.0 if raw_url else 0.0))
    job_id = _create_job("magic", "⚡ Creando Shorts automáticos en 1 clic...", sid=ws.sid, est_total_sec=est_sec)

    def _worker() -> None:
        _HEAVY_JOB_SEM.acquire()
        temp_vod_slices: List[Path] = []
        created_export_paths: List[Path] = []
        try:
            _check_job_active(job_id)
            cfg = AUTOPILOT.load_config()
            gemini_key = str(cfg.get("gemini_api_key", ""))
            creator = (req.streamer_name or "").strip()
            video_title = "Clip en directo"
            clip_len = float(req.clip_duration_sec or cfg.get("clip_duration_sec", 24))
            shortfall_reason = ""
            is_vod_mode = bool(raw_url and is_long_vod_url(raw_url))

            if is_vod_mode:
                kick_slug_hint = extract_kick_channel_slug(raw_url)
                if kick_slug_hint and not creator:
                    creator = kick_slug_hint
                _update_job(
                    job_id,
                    progress=6.0,
                    message=("🔴 Conectando con el directo de Kick en tiempo real..." if kick_slug_hint else "Analizando repetición del stream largo (VOD)..."),
                )
                vod_s = float(req.vod_start_min) * 60.0 if req.vod_start_min is not None else None
                vod_e = float(req.vod_end_min) * 60.0 if req.vod_end_min is not None else None
                vod_res = download_vod_slices(
                    BASE_DIR,
                    raw_url,
                    ws.sources_dir,
                    num_slices=req.num_clips,
                    clip_len=clip_len,
                    vod_start_sec=vod_s,
                    vod_end_sec=vod_e,
                    cookies_file=ws.cookies_file,
                    progress_cb=lambda pct, msg: _update_job(job_id, progress=pct, message=msg),
                )
                slices = vod_res.get("slices") or []
                if not slices:
                    raise RuntimeError("No se pudieron descargar tramos válidos de esa repetición del stream.")
                temp_vod_slices = [s["path"] for s in slices]
                if PUBLIC_SESSIONS and int(_get_session_quota(ws)["used_bytes"]) > MAX_USER_QUOTA_BYTES:
                    for sp in temp_vod_slices:
                        sp.unlink(missing_ok=True)
                    raise RuntimeError(_QUOTA_EXCEEDED_MSG)

                src = slices[0]["path"]
                video_title = str(vod_res.get("vod_title") or req.title_hint or creator or "Stream completo").strip()
                cleaned_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", video_title[:28]).strip("_") or "stream_vod"
                _ensure_thumb(src, "src", ws.thumbs_dir)
                _update_job(job_id, progress=34.0, message="Detectando cámara del streamer en el directo...")
                cam_info = detect_streamer_webcam(src)
                has_cam = bool(cam_info.get("found"))
                is_fullscreen = bool(cam_info.get("fullscreen_cam"))
                is_irl = bool(cam_info.get("is_irl"))
                if not creator:
                    try:
                        id_box = cam_info if has_cam else None
                        ident = identify_streamer_face(src, ws.faces_dir, cam_box=id_box)
                        if ident and ident.get("recognized"):
                            creator = str(ident.get("name", ""))
                    except Exception:
                        pass
                if not creator:
                    creator = "Streamer"
                if has_cam:
                    try:
                        capture_streamer_face_from_video(src, 3.0, ws.faces_dir, creator, cam_box=cam_info)
                    except Exception:
                        pass

                _update_job(job_id, progress=42.0, message=f"Buscando mejores momentos en {len(slices)} tramo(s) del stream...")
                picks: List[Dict[str, Any]] = []
                for s_idx, sl in enumerate(slices):
                    sl_path: Path = sl["path"]
                    sl_dur = float(probe_video(sl_path).get("duration") or 0.0)
                    if sl_dur < 6.0:
                        continue
                    sub_picks = analyze_video_for_autopilot(
                        sl_path,
                        video_title=video_title,
                        num_clips=1,
                        clip_len=min(clip_len, sl_dur),
                        gemini_api_key=gemini_key,
                        creator_name=creator,
                        custom_hook="",
                        faces_dir=ws.faces_dir,
                        is_gta6=req.is_gta6,
                        skip_transcribe=False,
                    )
                    if not sub_picks:
                        sub_picks = [{"start": 0.0, "end": round(min(clip_len, sl_dur), 2), "hook_text": ""}]
                    pk = sub_picks[0]
                    pk["_slice_path"] = sl_path
                    pk["_vod_offset_sec"] = float(sl.get("vod_offset_sec") or 0.0)
                    picks.append(pk)
                if len(picks) < req.num_clips:
                    shortfall_reason = f"La repetición o tramo elegido solo permitió sacar {len(picks)} de {req.num_clips} Shorts posibles."
            else:
                if raw_url:
                    _update_job(job_id, progress=6.0, message="Descargando video y subtítulos...")
                    rem_bytes = MAX_USER_QUOTA_BYTES - int(_get_session_quota(ws)["used_bytes"])
                    max_dl_mb = max(50, rem_bytes // (1024 * 1024)) if PUBLIC_SESSIONS else 2000
                    src = download_video_url(
                        BASE_DIR,
                        raw_url,
                        ws.sources_dir,
                        progress_cb=lambda pct, msg: _update_job(job_id, progress=6.0 + pct * 0.24, message=msg),
                        quality="720",
                        cookies_file=ws.cookies_file,
                        title_hint=req.title_hint or creator or None,
                        max_filesize_mb=max_dl_mb,
                    )
                    if PUBLIC_SESSIONS and int(_get_session_quota(ws)["used_bytes"]) > MAX_USER_QUOTA_BYTES:
                        _purge_source_with_sidecars(src, ws.thumbs_dir)
                        raise RuntimeError(_QUOTA_EXCEEDED_MSG)
                    video_title = src.stem.replace("_", " ")
                else:
                    src = _resolve_in_dir(ws.sources_dir, raw_src)
                    _touch_file(src)
                    video_title = src.stem.replace("_", " ")

                cleaned_stem = re.sub(r"^stream_", "", src.stem, flags=re.IGNORECASE)
                cleaned_stem = re.sub(r"_(?:\d{4}[-_]\d{2}[-_]\d{2}.*|[a-f0-9]{4,8})$", "", cleaned_stem, flags=re.IGNORECASE)
                video_title = cleaned_stem.replace("_", " ").strip() or "Clip en directo"

                src_dur = float(probe_video(src).get("duration") or 0.0)
                if src_dur < 6.0:
                    raise RuntimeError("El video es demasiado corto (menos de 6 segundos) para generar un Short.")
                min_step = max(11.0, clip_len * 0.70)
                max_possible = 1 if src_dur < 18.0 else min(10, max(1, int(src_dur // min_step)))
                target_num = min(req.num_clips, max_possible)
                if req.num_clips > max_possible:
                    shortfall_reason = f"El video dura {int(round(src_dur))}s y solo permite máximo {max_possible} Short(s) sin repetir escenas (pediste {req.num_clips})."
                    _update_job(job_id, progress=31.0, message=f"ℹ️ {shortfall_reason}")

                _ensure_thumb(src, "src", ws.thumbs_dir)
                _update_job(job_id, progress=34.0, message="Detectando cámara del streamer...")
                cam_info = detect_streamer_webcam(src)
                has_cam = bool(cam_info.get("found"))
                is_fullscreen = bool(cam_info.get("fullscreen_cam"))
                is_irl = bool(cam_info.get("is_irl"))

                if not creator:
                    try:
                        id_box = cam_info if has_cam else None
                        ident = identify_streamer_face(src, ws.faces_dir, cam_box=id_box)
                        if ident and ident.get("recognized"):
                            creator = str(ident.get("name", ""))
                    except Exception:
                        pass
                if not creator:
                    first_tok = cleaned_stem.split("_")[0][:24] if cleaned_stem else ""
                    creator = first_tok if first_tok and first_tok.lower() not in {"stream", "video", "clip", "roblox", "magic"} else "Streamer"

                if has_cam:
                    try:
                        capture_streamer_face_from_video(src, min(3.0, max(0.5, src_dur * 0.25)), ws.faces_dir, creator, cam_box=cam_info)
                    except Exception:
                        pass

                _update_job(job_id, progress=46.0, message="Buscando los mejores momentos virales...")
                picks = analyze_video_for_autopilot(
                    src,
                    video_title=video_title,
                    num_clips=target_num,
                    clip_len=clip_len,
                    gemini_api_key=gemini_key,
                    creator_name=creator,
                    custom_hook="",
                    faces_dir=ws.faces_dir,
                    is_gta6=req.is_gta6,
                    skip_transcribe=False,
                )
                if not picks and src_dur >= 2.0:
                    picks = [{"start": 0.0, "end": round(src_dur, 2), "hook_text": ""}]
                if len(picks) < req.num_clips and not shortfall_reason:
                    shortfall_reason = f"Solo se encontraron {len(picks)} momento(s) distinto(s) de los {req.num_clips} solicitados."

            nocopy_beat = ensure_nocopy_viral_beat(MUSIC_DIR)
            manual_music_path: Optional[Path] = None
            if req.music_mode == "manual" and req.music_filename.strip():
                try:
                    manual_music_path = _resolve_music_file(ws, req.music_filename.strip())
                except HTTPException:
                    manual_music_path = None

            exported: List[Dict[str, Any]] = []
            total_p = max(1, len(picks))

            for idx, pick in enumerate(picks):
                _check_job_active(job_id)
                clip_src = Path(pick.get("_slice_path") or src)
                clip_src_probe = probe_video(clip_src)
                src_has_soft_subs = bool(clip_src_probe.get("has_subtitle_stream", False))
                st = float(pick["start"])
                en = float(pick["end"])
                pct_base = 55.0 + (idx / total_p) * 42.0
                _update_job(job_id, progress=pct_base, message=f"Editando Short {idx + 1}/{total_p} en 1080×1920...")

                use_cam_split = bool(has_cam and not is_irl and not is_fullscreen and req.cam_mode != "gameplay_only")
                focus = detect_gameplay_focus(
                    clip_src, st, en, cam_box=(cam_info if use_cam_split else None)
                )
                baked_info = detect_baked_subtitles(clip_src, st, en)
                already_has_subs = src_has_soft_subs or bool(baked_info.get("has_baked_subs"))
                is_heavy_edit = bool(focus.get("heavy_edit", False))

                if bool(focus.get("is_already_vertical")):
                    framing = "crop_fill"
                elif use_cam_split:
                    framing = "streamer_cam"
                elif already_has_subs:
                    framing = "blur_fit"
                elif bool(focus.get("centered_talking_head")) and not is_heavy_edit:
                    framing = "crop_fill"
                else:
                    framing = "blur_center"

                auto_zoom = (
                    not bool(focus.get("is_already_vertical"))
                    and bool(focus.get("track_points") or (focus.get("needs_zoom", False) and float(focus.get("zoom_factor", 1.0)) > 1.04))
                    and not is_heavy_edit
                )

                audio_prof = analyze_audio_profile(clip_src, st, en)
                has_orig_music = bool(audio_prof.get("has_music"))
                is_music_dominant = bool(audio_prof.get("is_music_dominant"))

                if req.music_mode == "none":
                    use_music = None
                elif req.music_mode == "manual":
                    use_music = manual_music_path or nocopy_beat
                elif req.music_mode == "auto_always":
                    use_music = nocopy_beat
                elif is_heavy_edit or has_orig_music:
                    use_music = None
                else:
                    use_music = nocopy_beat

                sub_mode = "none" if not req.subtitles_enabled else (req.subtitles_mode or "auto").strip().lower()

                if sub_mode == "none":
                    clip_subs = []
                elif sub_mode == "auto" and already_has_subs:
                    _update_job(
                        job_id,
                        progress=min(92.0, pct_base + 2.0),
                        message=f"Short {idx + 1}/{total_p}: subtítulos ya detectados en el video (evitando duplicado)...",
                    )
                    clip_subs = []
                elif sub_mode == "auto" and is_music_dominant:
                    _update_job(
                        job_id,
                        progress=min(92.0, pct_base + 2.0),
                        message=f"Short {idx + 1}/{total_p}: música/canción detectada (sin subtítulos erróneos)...",
                    )
                    clip_subs = []
                else:
                    clip_subs = pick.get("subtitles") or []
                    if not clip_subs:
                        _update_job(
                            job_id,
                            progress=min(92.0, pct_base + 2.0),
                            message=f"Escuchando voz y generando subtítulos (Short {idx + 1}/{total_p})...",
                        )
                        clip_subs = transcribe_clip_subtitles(
                            clip_src, st, en, allow_over_music=(sub_mode == "always")
                        )

                skip_hook_overlay = is_heavy_edit or req.hook_size <= 0 or bool(baked_info.get("has_top_text"))
                stem_base = re.sub(r"[^A-Za-z0-9_-]+", "_", (cleaned_stem if is_vod_mode else clip_src.stem)[:18])
                out_name = f"magic_{stem_base}_{idx + 1}_{uuid.uuid4().hex[:4]}.mp4"
                out_path = ws.exports_dir / out_name
                tmp_out = ws.exports_dir / f".rendering_{out_name}"
                try:
                    render_settings = {
                        "start": st,
                        "end": en,
                        "framing": framing,
                        "cam_pos": "bottom",
                        "cam_x": float(cam_info.get("cam_x", 0.015)),
                        "cam_y": float(cam_info.get("cam_y", 0.66)),
                        "cam_w": float(cam_info.get("cam_w", 0.26)),
                        "cam_h": float(cam_info.get("cam_h", 0.32)),
                        "hook_text": "" if skip_hook_overlay else pick.get("hook_text", ""),
                        "hook_color": "#FFFFFF",
                        "hook_bg": True,
                        "hook_size": int(req.hook_size),
                        "watermark": req.watermark.strip() or "@ViceClipsrs",
                        "watermark_size": int(req.watermark_size),
                        "brightness": float(cfg.get("brightness", 0.02)),
                        "contrast": float(cfg.get("contrast", 1.15)),
                        "saturation": float(cfg.get("saturation", 1.32)),
                        "focus_x": float(focus["focus_x"]),
                        "focus_y": float(focus["focus_y"]),
                        "auto_zoom": auto_zoom,
                        "zoom_factor": float(focus.get("zoom_factor", 1.26)),
                        "focus_track": list(focus.get("track_points") or []),
                        "music_volume": float(req.music_volume),
                        "sub_color": "#FFE600",
                        "sub_style": "outline",
                        "sub_size": int(req.sub_size),
                        "subtitles": clip_subs,
                    }
                    render_clip(
                        source_path=clip_src,
                        output_path=tmp_out,
                        settings=render_settings,
                        music_path=use_music,
                        progress_cb=lambda p, msg, base=pct_base: _update_job(
                            job_id,
                            progress=min(96.0, base + (p / 100.0) * (40.0 / total_p)),
                            message=f"Short {idx + 1}/{total_p}: {msg}",
                        ),
                    )

                    smart_meta = generate_smart_clip_metadata(
                        streamer_name=creator,
                        subtitles=clip_subs,
                        video_title=video_title,
                        source_url=raw_url,
                        gemini_api_key=gemini_key,
                        clip_index=idx + 1,
                        title_style=req.title_style,
                        is_gta6=req.is_gta6,
                    )
                    cover_name = f"cover_{out_path.stem}.jpg"
                    cover_path = ws.thumbs_dir / cover_name
                    try:
                        generate_viral_thumbnail(
                            tmp_out,
                            cover_path,
                            headline=smart_meta["thumb_headline"],
                            streamer_name=creator,
                            cam_box=cam_info if has_cam else None,
                            faces_dir=ws.faces_dir,
                            source_path=clip_src,
                            timestamp_sec=(st + en) / 2.0,
                            is_gta6=req.is_gta6,
                        )
                    except Exception:
                        pass

                    meta_payload = {
                        "clip_filename": out_path.name,
                        "source_filename": src.name if not is_vod_mode else "",
                        "source_url": raw_url,
                        "start": st,
                        "end": en,
                        "streamer_name": creator,
                        "has_bg_music_added": use_music is not None,
                        "focus": focus,
                        "edit_settings": {
                            **render_settings,
                            "music_filename": use_music.name if use_music else "",
                        },
                        **smart_meta,
                        "created_at": time.time(),
                    }
                    (ws.exports_dir / f"{out_path.stem}.json").write_text(
                        json.dumps(meta_payload, indent=2, ensure_ascii=False),
                        encoding="utf-8",
                    )
                    _check_job_active(job_id)
                    tmp_out.replace(out_path)
                    created_export_paths.append(out_path)
                except Exception:
                    tmp_out.unlink(missing_ok=True)
                    raise
                info = probe_video(out_path)
                thumb = _ensure_thumb(out_path, "exp", ws.thumbs_dir)
                exported.append(
                    {
                        "filename": out_path.name,
                        "url": f"/media/export/{out_path.name}",
                        "thumbnail": thumb,
                        "cover_url": f"/media/cover/{cover_name}" if cover_path.exists() else "",
                        **smart_meta,
                        **info,
                    }
                )

            _check_job_active(job_id)
            if len(exported) < req.num_clips:
                warn_msg = shortfall_reason or f"Solo se pudieron sacar {len(exported)} de {req.num_clips} Shorts solicitados con momentos distintos."
                _update_job(
                    job_id,
                    status="done",
                    progress=100.0,
                    message=f"⚠️ Se crearon {len(exported)}/{req.num_clips} Shorts ({warn_msg})",
                    result={"exports": exported, "go_to_publish": True, "warning": warn_msg},
                )
            else:
                _update_job(
                    job_id,
                    status="done",
                    progress=100.0,
                    message=f"⚡ {len(exported)} Shorts listos en Listo para Subir",
                    result={"exports": exported, "go_to_publish": True},
                )
        except _JobCancelledError:
            for ep in created_export_paths:
                st = ep.stem
                ep.unlink(missing_ok=True)
                (ws.exports_dir / f"{st}.json").unlink(missing_ok=True)
                (ws.thumbs_dir / f"exp_{st}.jpg").unlink(missing_ok=True)
                (ws.thumbs_dir / f"cover_{st}.jpg").unlink(missing_ok=True)
            _update_job(job_id, status="cancelled", message="⛔ Edición cancelada; se borró todo lo parcial.")
        except Exception as exc:
            print(f"[magic_clip {job_id}] error: {exc}", flush=True)
            _update_job(job_id, status="error", error=str(exc), message=f"Error: {exc}")
        finally:
            for sp in temp_vod_slices:
                sp.unlink(missing_ok=True)
            _HEAVY_JOB_SEM.release()

    threading.Thread(target=_worker, daemon=True).start()
    return {"job_id": job_id}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> Dict[str, Any]:
    ws = _get_ws()
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job or (PUBLIC_SESSIONS and job.get("sid") != ws.sid):
            raise HTTPException(status_code=404, detail="Trabajo no encontrado")
        job["cancelled"] = True
        if job.get("status") == "running":
            job["status"] = "cancelled"
            job["message"] = "⛔ Edición cancelada; borrando archivos parciales..."
    for f in ws.exports_dir.glob(".rendering_*"):
        if f.is_file():
            f.unlink(missing_ok=True)
    return {"cancelled": True, "job_id": job_id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> Dict[str, Any]:
    ws = _get_ws()
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job or (PUBLIC_SESSIONS and job.get("sid") != ws.sid):
            raise HTTPException(status_code=404, detail="Trabajo no encontrado")
        payload = dict(job)
    now = time.time()
    created = float(payload.get("created_at") or now)
    elapsed = max(0, int(round(now - created)))
    pct = float(payload.get("progress") or 0.0)
    est_total = float(payload.get("est_total_sec") or 40.0)
    if payload.get("status") in ("done", "error", "cancelled"):
        eta = 0
    elif pct >= 10.0 and elapsed >= 2:
        eta = max(1, int(round(elapsed * (100.0 - pct) / pct)))
    else:
        eta = max(3, int(round(est_total - elapsed)))
    payload["elapsed_sec"] = elapsed
    payload["eta_sec"] = eta
    return payload


@app.delete("/api/library/clear-all")
def clear_user_library() -> Dict[str, Any]:
    ws = _get_ws()
    removed = 0
    for f in list(ws.sources_dir.iterdir()):
        if f.is_file():
            _purge_source_with_sidecars(f, ws.thumbs_dir)
            removed += 1
    for f in list(ws.exports_dir.iterdir()):
        if f.is_file():
            stem = f.stem
            f.unlink(missing_ok=True)
            (ws.exports_dir / f"{stem}.json").unlink(missing_ok=True)
            (ws.thumbs_dir / f"exp_{stem}.jpg").unlink(missing_ok=True)
            (ws.thumbs_dir / f"cover_{stem}.jpg").unlink(missing_ok=True)
            removed += 1
    return {"removed": removed, "quota": _get_session_quota(ws)}


@app.delete("/api/library/{kind}/{filename}")
def delete_item(kind: str, filename: str) -> Dict[str, Any]:
    ws = _get_ws()
    if kind == "music" and PUBLIC_SESSIONS:
        raise HTTPException(status_code=403, detail="No puedes borrar música compartida del servidor")
    target_dir = {"source": ws.sources_dir, "export": ws.exports_dir, "music": MUSIC_DIR}.get(kind)
    if not target_dir:
        raise HTTPException(status_code=400, detail="Tipo inválido")
    target = _resolve_in_dir(target_dir, filename)
    if kind == "source":
        _purge_source_with_sidecars(target, ws.thumbs_dir)
    elif kind == "export":
        stem = target.stem
        target.unlink(missing_ok=True)
        (ws.exports_dir / f"{stem}.json").unlink(missing_ok=True)
        (ws.thumbs_dir / f"exp_{stem}.jpg").unlink(missing_ok=True)
        (ws.thumbs_dir / f"cover_{stem}.jpg").unlink(missing_ok=True)
    else:
        target.unlink(missing_ok=True)
    return {"deleted": filename, "quota": _get_session_quota(ws)}


@app.post("/api/open-exports-folder")
def open_exports_folder() -> Dict[str, Any]:
    ws = _get_ws()
    if os.name == "nt":
        subprocess.Popen(["explorer", str(ws.exports_dir)])
    return {"ok": True} if PUBLIC_SESSIONS else {"path": str(ws.exports_dir)}


@app.post("/api/captions/generate")
def generate_captions(req: CaptionRequest) -> Dict[str, Any]:
    topic = req.topic.strip() or "este directo"
    hook = req.hook_text.strip() or f"¿Viste este clip de {topic}?"
    cat = req.category.lower()
    is_gta = any(k in f"{topic} {hook}".lower() for k in ("gta", "vice city", "rockstar", "leonida"))
    tag_slug = re.sub(r"[^a-zA-Z0-9]", "", topic) or "Stream"

    titles_by_cat = {
        "secretos": [
            f"¡Nadie notó este momento con {topic}! 🤯",
            f"Lo que acaba de pasar con {topic} no tiene sentido 👀",
            f"¿Te fijaste en la reacción de {topic}? 🔥",
        ],
        "trailer": [
            f"¡{topic} la rompió por completo aquí! 🚨🔥",
            f"El clip más épico de {topic} en directo 🎬",
            f"Todos hablando de este momento de {topic} 💥",
        ],
        "mapa": [
            f"¡No me esperaba este giro de {topic}! 😂🔥",
            f"Momento surrealista en el stream de {topic} 💀",
            f"{topic} no pudo aguantar la risa aquí 😭",
        ],
        "teorias": [
            f"¡{topic} dijo lo que nadie se atrevía! 🎙️🔥",
            f"¿Tú qué opinas de lo que dijo {topic}? 👀",
            f"Esta frase de {topic} se va a hacer viral 💬",
        ],
    }
    base_titles = titles_by_cat.get(cat, titles_by_cat["secretos"])

    if is_gta:
        hashtag_sets = {
            "tiktok": f"#GTA6 #GTAVI #{tag_slug} #ViceCity #RockstarGames #Gaming #FYP #ParaTi",
            "reels": f"#GTA6 #GTAVI #{tag_slug} #RockstarGames #GamingReels #GamerEspañol",
            "shorts": f"#GTA6 #GTAVI #{tag_slug} #Shorts #Gaming",
        }
    else:
        hashtag_sets = {
            "tiktok": f"#{tag_slug} #Clips #Twitch #Kick #Directos #Viral #Streamers #ParaTi #FYP",
            "reels": f"#{tag_slug} #ClipsVirales #ReelsGaming #StreamEspañol #Kick #Twitch",
            "shorts": f"#{tag_slug} #Shorts #Clips #Twitch #Kick #Streaming #Viral",
        }
    tags = hashtag_sets.get(req.platform.lower(), hashtag_sets["tiktok"])

    descriptions = [
        f"{hook}\n\nMomentazo de {topic} que todo el chat estuvo comentando. ¿Qué opinas tú? Te leo 👇\n\n{tags}",
        f"{base_titles[0]}\n\nGuarda este clip y mándaselo a tu amigo para que lo vea 🔥\n\n{tags}",
    ]

    return {
        "titles": base_titles,
        "descriptions": descriptions,
        "hashtags": tags,
    }


@app.get("/media/source/{filename}")
def serve_source(filename: str, download: int = 0) -> FileResponse:
    p = _resolve_in_dir(_get_ws().sources_dir, filename)
    _touch_file(p)
    if download:
        return FileResponse(p, filename=p.name)
    return FileResponse(p)


@app.get("/media/export/{filename}")
def serve_export(filename: str, download: int = 0) -> FileResponse:
    p = _resolve_in_dir(_get_ws().exports_dir, filename)
    if download:
        return FileResponse(p, filename=p.name)
    return FileResponse(p)


@app.get("/media/music/{filename}")
def serve_music(filename: str, download: int = 0) -> FileResponse:
    p = _resolve_music_file(_get_ws(), filename)
    if download:
        return FileResponse(p, filename=p.name)
    return FileResponse(p)


@app.get("/media/thumb/{filename}")
def serve_thumb(filename: str) -> FileResponse:
    return FileResponse(_resolve_in_dir(_get_ws().thumbs_dir, filename))


@app.get("/media/cover/{filename}")
def serve_cover(filename: str, download: int = 0) -> FileResponse:
    p = _resolve_in_dir(_get_ws().thumbs_dir, filename)
    if download:
        return FileResponse(p, filename=p.name)
    return FileResponse(p)


@app.get("/media/showcase/{filename}")
def serve_showcase_file(filename: str) -> FileResponse:
    return FileResponse(_resolve_in_dir(SHOWCASE_DIR, filename))


# ---------------- HIDDEN MODERATION DASHBOARD ----------------
def _resolve_mod_session_ws(sid: str) -> SessionPaths:
    if sid == "local" and not PUBLIC_SESSIONS:
        return DEFAULT_WS
    if not re.fullmatch(r"[a-f0-9]{16,32}", sid or ""):
        raise HTTPException(status_code=404, detail="Sesión inválida")
    root = SESSIONS_DIR / sid
    if not root.exists():
        raise HTTPException(status_code=404, detail="Sesión no encontrada")
    return SessionPaths(
        sid=sid,
        sources_dir=root / "sources",
        exports_dir=root / "exports",
        thumbs_dir=root / "thumbs",
        faces_dir=root / "faces",
        creds_dir=root / "credentials",
        music_dir=root / "music",
    )


class ModAuthRequest(BaseModel):
    password: str = Field(..., min_length=4, max_length=120)


@app.post("/api/mod/{mod_key}/auth")
def mod_auth_login(mod_key: str, req: ModAuthRequest, request: Request) -> JSONResponse:
    expected_key = _verify_mod_key(mod_key)
    client_ip = _get_client_ip(request)
    if not _sliding_window_allow(_MOD_AUTH_FAILS, client_ip, max_hits=8, window_sec=600.0):
        raise HTTPException(status_code=429, detail="Demasiados intentos. Espera unos minutos.")
    pwd = req.password.strip()
    if len(pwd) < 6:
        raise HTTPException(status_code=400, detail="Usa al menos 6 caracteres para tu contraseña.")
    if not _MOD_PASS_FILE.exists():
        _MOD_PASS_FILE.write_text(_hash_mod_pass(pwd), encoding="utf-8")
        try:
            os.chmod(_MOD_PASS_FILE, 0o600)
        except Exception:
            pass
    elif not _check_mod_pass(pwd):
        raise HTTPException(status_code=401, detail="Contraseña incorrecta")

    exp_ts = int(time.time()) + 86400 * 7
    val = _mod_sign_cookie(expected_key, exp_ts)
    resp = JSONResponse({"ok": True})
    is_https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"
    resp.set_cookie(
        key="vice_mod_auth",
        value=val,
        max_age=86400 * 7,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    return resp


@app.post("/api/mod/{mod_key}/logout")
def mod_auth_logout(mod_key: str) -> JSONResponse:
    _verify_mod_key(mod_key)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("vice_mod_auth", path="/")
    return resp


@app.get("/api/mod/{mod_key}/summary")
def mod_summary(mod_key: str, request: Request) -> Dict[str, Any]:
    _require_mod_auth(request, mod_key)
    now = time.time()
    with _VISITORS_LOCK:
        visitors = [dict(v) for v in _ACTIVE_VISITORS.values() if now - float(v.get("last_seen", 0.0)) <= 900.0]
    online_2m = [v for v in visitors if now - float(v.get("last_seen", 0.0)) <= 120.0]
    visitors.sort(key=lambda x: x.get("last_seen", 0.0), reverse=True)
    for v in visitors:
        v["ago_sec"] = max(0, int(round(now - float(v.get("last_seen", now)))))

    with JOBS_LOCK:
        running_jobs = [
            {
                "id": j.get("id"),
                "sid": str(j.get("sid", ""))[:10],
                "label": j.get("label", ""),
                "progress": round(float(j.get("progress") or 0.0), 1),
                "message": j.get("message", ""),
            }
            for j in JOBS.values()
            if j.get("status") == "running"
        ]

    session_roots: List[tuple[str, SessionPaths]] = []
    if PUBLIC_SESSIONS and SESSIONS_DIR.exists():
        for sd in SESSIONS_DIR.iterdir():
            if sd.is_dir():
                session_roots.append((
                    sd.name,
                    SessionPaths(
                        sid=sd.name,
                        sources_dir=sd / "sources",
                        exports_dir=sd / "exports",
                        thumbs_dir=sd / "thumbs",
                        faces_dir=sd / "faces",
                        creds_dir=sd / "credentials",
                        music_dir=sd / "music",
                    ),
                ))
    else:
        session_roots.append(("local", DEFAULT_WS))

    recent_clips: List[Dict[str, Any]] = []
    total_bytes = 0
    for sid, ws_p in session_roots:
        for d in (ws_p.sources_dir, ws_p.exports_dir):
            if d.exists():
                for f in d.iterdir():
                    if f.is_file():
                        try:
                            total_bytes += f.stat().st_size
                        except OSError:
                            pass
        if not ws_p.exports_dir.exists():
            continue
        for f in ws_p.exports_dir.iterdir():
            if not (f.is_file() and f.suffix.lower() == ".mp4" and not f.name.startswith(".")):
                continue
            try:
                st = f.stat()
            except OSError:
                continue
            meta: Dict[str, Any] = {}
            mf = ws_p.exports_dir / f"{f.stem}.json"
            if mf.exists():
                try:
                    meta = json.loads(mf.read_text(encoding="utf-8"))
                except Exception:
                    meta = {}
            cover_name = f"cover_{f.stem}.jpg"
            cover_exists = (ws_p.thumbs_dir / cover_name).exists()
            recent_clips.append(
                {
                    "sid": sid,
                    "filename": f.name,
                    "title": meta.get("title") or f.stem,
                    "streamer": meta.get("streamer_name") or "",
                    "source_url": meta.get("source_url") or "",
                    "size_mb": round(st.st_size / (1024 * 1024), 2),
                    "mtime": st.st_mtime,
                    "ago_sec": max(0, int(round(now - st.st_mtime))),
                    "video_url": f"/api/mod/{mod_key}/media/{sid}/export/{f.name}",
                    "cover_url": f"/api/mod/{mod_key}/media/{sid}/thumb/{cover_name}" if cover_exists else "",
                }
            )

    recent_clips.sort(key=lambda x: x["mtime"], reverse=True)
    disk = shutil.disk_usage(BASE_DIR)
    return {
        "online_2m": len(online_2m),
        "active_15m": len(visitors),
        "total_sessions": len(session_roots),
        "running_jobs": running_jobs,
        "visitors": visitors[:40],
        "recent_clips": recent_clips[:48],
        "total_clips_found": len(recent_clips),
        "sessions_mb": round(total_bytes / (1024 * 1024), 1),
        "disk_free_gb": round(disk.free / (1024 ** 3), 2),
    }


@app.get("/api/mod/{mod_key}/media/{sid}/{kind}/{filename}")
def mod_serve_media(mod_key: str, sid: str, kind: str, filename: str, request: Request) -> FileResponse:
    _require_mod_auth(request, mod_key)
    ws_p = _resolve_mod_session_ws(sid)
    target_dir = ws_p.exports_dir if kind == "export" else (ws_p.thumbs_dir if kind == "thumb" else ws_p.sources_dir)
    return FileResponse(_resolve_in_dir(target_dir, filename))


@app.delete("/api/mod/{mod_key}/clip/{sid}/{filename}")
def mod_delete_clip(mod_key: str, sid: str, filename: str, request: Request) -> Dict[str, Any]:
    _require_mod_auth(request, mod_key)
    ws_p = _resolve_mod_session_ws(sid)
    target = _resolve_in_dir(ws_p.exports_dir, filename)
    stem = target.stem
    target.unlink(missing_ok=True)
    for extra in (ws_p.exports_dir / f"{stem}.json", ws_p.thumbs_dir / f"exp_{stem}.jpg", ws_p.thumbs_dir / f"cover_{stem}.jpg"):
        extra.unlink(missing_ok=True)
    return {"deleted": filename, "sid": sid}


@app.delete("/api/mod/{mod_key}/session/{sid}")
def mod_delete_session(mod_key: str, sid: str, request: Request) -> Dict[str, Any]:
    _require_mod_auth(request, mod_key)
    _resolve_mod_session_ws(sid)
    root = SESSIONS_DIR / sid
    if sid != "local" and root.exists():
        shutil.rmtree(root, ignore_errors=True)
    return {"deleted_session": sid}


@app.get("/mod/{mod_key}", response_class=HTMLResponse)
def mod_dashboard_page(mod_key: str, request: Request) -> HTMLResponse:
    expected_key = _verify_mod_key(mod_key)
    authed = _is_mod_authenticated(request, expected_key)
    needs_setup = not _MOD_PASS_FILE.exists()
    if not authed:
        title_txt = "Configura tu Contraseña Privada" if needs_setup else "Acceso Privado de Moderación"
        btn_txt = "Guardar Contraseña y Entrar" if needs_setup else "Entrar al Panel"
        sub_txt = (
            "Solo tendrás acceso tú con esta URL secreta + tu contraseña personal (mín. 6 caracteres)."
            if needs_setup
            else "Introduce tu contraseña de administrador para abrir el panel."
        )
        gate_html = f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="robots" content="noindex, nofollow" />
  <title>Moderación Privada — ViceClips</title>
  <style>
    * {{ box-sizing:border-box; }}
    body {{ min-height:100vh; margin:0; display:flex; align-items:center; justify-content:center; padding:20px; background:#090b10; color:#eef2f7; font-family:Inter,system-ui,sans-serif; }}
    .box {{ width:min(420px,100%); background:#12161f; border:1px solid rgba(255,107,26,0.45); border-radius:18px; padding:28px 24px; box-shadow:0 24px 64px rgba(0,0,0,0.75); }}
    h1 {{ margin:0 0 8px; font-size:20px; font-weight:900; }}
    p {{ margin:0 0 18px; font-size:13.5px; color:#94a3b8; line-height:1.45; }}
    input {{ width:100%; padding:12px 14px; border-radius:10px; border:1px solid rgba(255,255,255,0.16); background:#090b10; color:#fff; font-size:15px; margin-bottom:12px; }}
    button {{ width:100%; padding:12px; border:none; border-radius:10px; background:#ff6b1a; color:#fff; font-weight:800; font-size:14.5px; cursor:pointer; }}
    .err {{ color:#fda4af; font-size:13px; margin-top:10px; min-height:18px; }}
  </style>
</head>
<body>
  <form class="box" id="mod-auth-form">
    <h1>🔐 {title_txt}</h1>
    <p>{sub_txt}</p>
    <input type="password" id="mod-pwd" placeholder="Contraseña privada (mín. 6 caracteres)" autocomplete="current-password" required autofocus />
    <button type="submit">{btn_txt}</button>
    <div class="err" id="mod-err"></div>
  </form>
  <script>
    const KEY = {json.dumps(expected_key)};
    document.getElementById("mod-auth-form").addEventListener("submit", async (e) => {{
      e.preventDefault();
      const err = document.getElementById("mod-err");
      err.textContent = "";
      const password = document.getElementById("mod-pwd").value;
      const r = await fetch(`/api/mod/${{KEY}}/auth`, {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ password }}),
      }});
      const d = await r.json().catch(() => ({{}}));
      if (!r.ok) {{
        err.textContent = d.detail || "Acceso denegado";
        return;
      }}
      window.location.reload();
    }});
  </script>
</body>
</html>"""
        return HTMLResponse(content=gate_html, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"})
    html_doc = f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="robots" content="noindex, nofollow" />
  <title>Moderación Privada — ViceClips</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin:0; padding:22px; background:#090b10; color:#eef2f7; font-family:Inter,system-ui,-apple-system,sans-serif; }}
    .wrap {{ max-width:1360px; margin:0 auto; }}
    .top {{ display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; margin-bottom:18px; }}
    .title {{ font-size:22px; font-weight:900; display:flex; align-items:center; gap:10px; }}
    .pill {{ padding:4px 10px; border-radius:999px; font-size:12px; font-weight:800; background:rgba(16,185,129,0.16); border:1px solid rgba(16,185,129,0.5); color:#6ee7b7; }}
    .stats {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:12px; margin-bottom:20px; }}
    .stat-card {{ background:#12161f; border:1px solid rgba(255,255,255,0.1); border-radius:14px; padding:14px 16px; }}
    .stat-num {{ font-size:28px; font-weight:900; color:#ff9f43; margin-top:4px; }}
    .stat-lbl {{ font-size:12px; color:#94a3b8; font-weight:700; }}
    .sec {{ background:#12161f; border:1px solid rgba(255,255,255,0.1); border-radius:16px; padding:16px; margin-bottom:18px; }}
    .sec h2 {{ margin:0 0 12px; font-size:16px; }}
    .visitors-list {{ display:flex; flex-wrap:wrap; gap:8px; }}
    .vis-chip {{ padding:6px 10px; border-radius:10px; background:#0b0e14; border:1px solid rgba(255,255,255,0.1); font-size:12px; }}
    .clips-grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(250px,1fr)); gap:14px; }}
    .clip-card {{ background:#0b0e14; border:1px solid rgba(255,255,255,0.12); border-radius:14px; overflow:hidden; display:flex; flex-direction:column; }}
    .clip-card video {{ width:100%; aspect-ratio:9/16; max-height:360px; background:#000; object-fit:contain; }}
    .clip-body {{ padding:10px 12px; display:flex; flex-direction:column; gap:6px; font-size:12.5px; flex:1; }}
    .btn {{ cursor:pointer; border:none; border-radius:9px; padding:7px 11px; font-weight:700; font-size:12px; }}
    .btn-ref {{ background:#ff6b1a; color:#fff; }}
    .btn-del {{ background:rgba(255,71,87,0.18); border:1px solid rgba(255,71,87,0.5); color:#fda4af; }}
    .btn-ses {{ background:rgba(245,158,11,0.16); border:1px solid rgba(245,158,11,0.45); color:#fcd34d; }}
    .muted {{ color:#94a3b8; font-size:11.5px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top">
      <div class="title">🛡️ Panel Oculto de Moderación <span class="pill" id="live-badge">EN VIVO</span></div>
      <div style="display:flex;gap:10px;align-items:center;">
        <span class="muted" id="last-upd">Actualizando...</span>
        <button class="btn btn-ref" onclick="loadMod()">🔄 Actualizar</button>
        <button class="btn btn-del" onclick="modLogout()">🔒 Salir</button>
      </div>
    </div>
    <div class="stats" id="stats-row"></div>
    <div class="sec">
      <h2>👥 Personas Conectadas (últimos 15 min) & Procesos</h2>
      <div id="visitors-box" class="visitors-list"></div>
    </div>
    <div class="sec">
      <h2>🎬 Clips Recientes Creados por Usuarios</h2>
      <div id="clips-grid" class="clips-grid"></div>
    </div>
  </div>
  <script>
    const KEY = {json.dumps(mod_key)};
    function fmtAgo(sec) {{
      if (sec < 60) return `hace ${{sec}}s`;
      if (sec < 3600) return `hace ${{Math.floor(sec/60)}}m`;
      return `hace ${{Math.floor(sec/3600)}}h`;
    }}
    function esc(s) {{ return String(s||"").replace(/[&<>"']/g, c => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}}[c])); }}
    async function delClip(sid, fn) {{
      if (!confirm(`¿Borrar el clip ${{fn}}?`)) return;
      await fetch(`/api/mod/${{KEY}}/clip/${{encodeURIComponent(sid)}}/${{encodeURIComponent(fn)}}`, {{method:"DELETE"}});
      loadMod();
    }}
    async function delSession(sid) {{
      if (!confirm(`¿Borrar TODA la sesión ${{sid}} y sus archivos?`)) return;
      await fetch(`/api/mod/${{KEY}}/session/${{encodeURIComponent(sid)}}`, {{method:"DELETE"}});
      loadMod();
    }}
    async function modLogout() {{
      await fetch(`/api/mod/${{KEY}}/logout`, {{method:"POST"}});
      window.location.reload();
    }}
    async function loadMod() {{
      try {{
        const r = await fetch(`/api/mod/${{KEY}}/summary?_=` + Date.now(), {{cache:"no-store"}});
        if (!r.ok) return;
        const d = await r.json();
        document.getElementById("last-upd").textContent = "Última lectura: " + new Date().toLocaleTimeString();
        document.getElementById("stats-row").innerHTML = `
          <div class="stat-card"><div class="stat-lbl">🟢 En la web ahora (&lt;2 min)</div><div class="stat-num">${{d.online_2m}}</div></div>
          <div class="stat-card"><div class="stat-lbl">👥 Activos (15 min)</div><div class="stat-num">${{d.active_15m}}</div></div>
          <div class="stat-card"><div class="stat-lbl">⚙️ Editando ahora</div><div class="stat-num">${{d.running_jobs.length}}</div></div>
          <div class="stat-card"><div class="stat-lbl">🎬 Clips totales recientes</div><div class="stat-num">${{d.total_clips_found}}</div></div>
          <div class="stat-card"><div class="stat-lbl">💾 Uso sesiones / Disco libre</div><div class="stat-num" style="font-size:20px;">${{d.sessions_mb}} MB / ${{d.disk_free_gb}} GB</div></div>`;
        const visHtml = (d.visitors || []).map(v => `<div class="vis-chip"><strong>${{esc(v.ip)}}</strong> • sid:<code>${{esc((v.sid||"").slice(0,8))}}</code> • ${{esc(v.last_path)}} <span class="muted">(${{fmtAgo(v.ago_sec)}})</span></div>`).join("");
        const jobsHtml = (d.running_jobs || []).map(j => `<div class="vis-chip" style="border-color:#ff6b1a;">⏳ ${{esc(j.label)}} (${{j.progress}}%) — ${{esc(j.message)}}</div>`).join("");
        document.getElementById("visitors-box").innerHTML = jobsHtml + (visHtml || '<span class="muted">Sin visitantes en los últimos 15 minutos.</span>');
        document.getElementById("clips-grid").innerHTML = (d.recent_clips || []).map(c => `
          <div class="clip-card">
            <video controls preload="none" ${{c.cover_url ? `poster="${{esc(c.cover_url)}}"` : ""}} src="${{esc(c.video_url)}}"></video>
            <div class="clip-body">
              <strong>${{esc(c.title)}}</strong>
              <div class="muted">Sesión: <code>${{esc(c.sid.slice(0,8))}}</code> • ${{c.size_mb}} MB • ${{fmtAgo(c.ago_sec)}}</div>
              ${{c.source_url ? `<div class="muted" style="word-break:break-all;">Fuente: ${{esc(c.source_url)}}</div>` : ""}}
              <div style="display:flex;gap:6px;margin-top:auto;padding-top:6px;">
                <button class="btn btn-del" style="flex:1;" onclick='delClip(${{JSON.stringify(c.sid)}}, ${{JSON.stringify(c.filename)}})'>🗑 Borrar Clip</button>
                <button class="btn btn-ses" onclick='delSession(${{JSON.stringify(c.sid)}})'>🔥 Sesión</button>
              </div>
            </div>
          </div>`).join("") || '<span class="muted">No hay clips recientes todavía.</span>';
      }} catch (e) {{}}
    }}
    loadMod();
    setInterval(loadMod, 8000);
  </script>
</body>
</html>"""
    return HTMLResponse(content=html_doc, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"})
