import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urljoin, urlparse
import urllib.request

import imageio_ffmpeg


def validate_public_http_url(url: str) -> str:
    """Validate that a user-supplied URL uses http/https and never targets loopback/private/metadata IPs (anti-SSRF)."""
    clean = (url or "").strip()
    if not clean or len(clean) > 4096 or clean.startswith("-"):
        raise ValueError("URL inválida")
    parsed = urlparse(clean)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Solo se permiten enlaces públicos http:// o https://")
    host = parsed.hostname.strip("[]").lower()
    if host in {"localhost", "metadata.google.internal"} or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("Destino de red interno no permitido")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"No se pudo resolver el dominio ({host})") from exc
    if not infos:
        raise ValueError("Dominio sin dirección IP válida")
    for info in infos:
        ip_str = info[4][0].split("%")[0]
        ip_obj = ipaddress.ip_address(ip_str)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError("Dirección IP privada o interna no permitida")
    return clean


def is_youtube_url(url: str) -> bool:
    """Return True when the URL points to a YouTube domain."""
    try:
        host = (urlparse((url or "").strip()).hostname or "").lower().strip(".")
    except Exception:
        return False
    return host in {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
    }


def get_ffmpeg_exe() -> str:
    """Return path to an executable named ffmpeg.exe (required by yt-dlp merging)."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    raw_exe = Path(imageio_ffmpeg.get_ffmpeg_exe())
    if raw_exe.name.lower() == "ffmpeg.exe":
        return str(raw_exe)
    scripts_ffmpeg = Path(sys.executable).resolve().parent / "ffmpeg.exe"
    if not scripts_ffmpeg.exists():
        shutil.copy2(raw_exe, scripts_ffmpeg)
    return str(scripts_ffmpeg)


def get_ytdlp_exe(base_dir: Path) -> str:
    """Return the yt-dlp executable path inside the venv or system PATH."""
    venv_ytdlp = base_dir / ".venv" / "Scripts" / "yt-dlp.exe"
    if venv_ytdlp.exists():
        return str(venv_ytdlp)
    system_ytdlp = shutil.which("yt-dlp")
    if system_ytdlp:
        return system_ytdlp
    return "yt-dlp"


def probe_video(video_path: Path) -> Dict[str, Any]:
    """Extract duration, resolution, fps, and audio presence using ffmpeg -i."""
    ffmpeg = get_ffmpeg_exe()
    cmd = [ffmpeg, "-hide_banner", "-i", str(video_path)]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    stderr = proc.stderr or ""

    duration = 0.0
    dur_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    if dur_match:
        h, m, s = dur_match.groups()
        duration = int(h) * 3600 + int(m) * 60 + float(s)

    width, height, fps = 1920, 1080, 30.0
    vid_match = re.search(
        r"Video:.*?,\s*(\d{2,5})x(\d{2,5})(?:\s*\[.*?\])?.*?(\d+(?:\.\d+)?)\s*(?:fps|tbr)",
        stderr,
    )
    if vid_match:
        width = int(vid_match.group(1))
        height = int(vid_match.group(2))
        try:
            fps = float(vid_match.group(3))
        except ValueError:
            fps = 30.0
    else:
        res_match = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", stderr)
        if res_match:
            width = int(res_match.group(1))
            height = int(res_match.group(2))

    has_audio = bool(re.search(r"Stream\s+#\d+:\d+.*?:\s*Audio:", stderr))
    has_subtitle_stream = bool(re.search(r"Stream\s+#\d+:\d+.*?:\s*Subtitle:", stderr))
    size_bytes = video_path.stat().st_size if video_path.exists() else 0

    return {
        "duration": round(duration, 2),
        "width": width,
        "height": height,
        "fps": round(fps, 2),
        "has_audio": has_audio,
        "has_subtitle_stream": has_subtitle_stream,
        "size_bytes": size_bytes,
    }


def generate_thumbnail(video_path: Path, thumb_path: Path, at_sec: float = 2.0) -> bool:
    """Create a JPEG thumbnail for a video."""
    ffmpeg = get_ffmpeg_exe()
    thumb_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-ss",
        f"{max(0.0, at_sec):.2f}",
        "-i",
        str(video_path),
        "-vframes",
        "1",
        "-vf",
        "scale=480:-2",
        "-q:v",
        "4",
        str(thumb_path),
    ]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0 or not thumb_path.exists():
        # Retry at t=0 for very short videos
        cmd[3] = "0.00"
        res = subprocess.run(cmd, capture_output=True)
    return res.returncode == 0 and thumb_path.exists()


def search_youtube(
    base_dir: Path,
    query: str,
    limit: int = 8,
    skip_age_restricted: bool = False,
) -> List[Dict[str, Any]]:
    """Search YouTube videos quickly using flat yt-dlp search with ytInitialData fallback."""
    ytdlp = get_ytdlp_exe(base_dir)
    max_n = max(1, min(limit, 15))
    search_expr = f"ytsearch{max_n}:{query}"
    cmd = [ytdlp]
    if shutil.which("deno"):
        cmd.extend(["--js-runtimes", "deno"])
    cmd.extend([
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        "--skip-download",
        search_expr,
    ])
    results: List[Dict[str, Any]] = []
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if skip_age_restricted and int(item.get("age_limit") or 0) >= 18:
                continue
            vid_id = item.get("id") or ""
            if not vid_id:
                continue
            url = item.get("url") or item.get("webpage_url") or f"https://www.youtube.com/watch?v={vid_id}"
            if not url.startswith("http"):
                url = f"https://www.youtube.com/watch?v={vid_id}"
            thumbs = item.get("thumbnails") or []
            thumb_url = thumbs[-1].get("url") if thumbs else f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg"
            results.append(
                {
                    "id": vid_id,
                    "title": item.get("title") or "Sin título",
                    "channel": item.get("channel") or item.get("uploader") or "YouTube",
                    "duration": item.get("duration") or 0,
                    "view_count": item.get("view_count") or 0,
                    "url": url,
                    "thumbnail": thumb_url,
                }
            )
    except Exception:
        pass

    if not results:
        # Fast direct YouTube HTML fallback if yt-dlp returned nothing
        try:
            import urllib.parse
            import urllib.request

            req = urllib.request.Request(
                "https://www.youtube.com/results?search_query=" + urllib.parse.quote(query),
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Accept-Language": "es-ES,es;q=0.9",
                },
            )
            html = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", "ignore")
            m = re.search(r"var ytInitialData = (\{.*?\});</script>", html)
            if m:
                data = json.loads(m.group(1))
                sections = (
                    data.get("contents", {})
                    .get("twoColumnSearchResultsRenderer", {})
                    .get("primaryContents", {})
                    .get("sectionListRenderer", {})
                    .get("contents", [])
                )
                for sec in sections:
                    for it in sec.get("itemSectionRenderer", {}).get("contents", []):
                        vr = it.get("videoRenderer")
                        if not vr:
                            continue
                        vid_id = vr.get("videoId") or ""
                        if not vid_id:
                            continue
                        runs = vr.get("title", {}).get("runs") or []
                        title = "".join(r.get("text", "") for r in runs) or "Sin título"
                        owner_runs = vr.get("ownerText", {}).get("runs") or []
                        channel = owner_runs[0].get("text", "YouTube") if owner_runs else "YouTube"
                        dur_txt = vr.get("lengthText", {}).get("simpleText", "")
                        dur_sec = 0
                        if dur_txt and ":" in dur_txt:
                            parts = [int(x) for x in dur_txt.split(":") if x.isdigit()]
                            for p in parts:
                                dur_sec = dur_sec * 60 + p
                        results.append(
                            {
                                "id": vid_id,
                                "title": title,
                                "channel": channel,
                                "duration": dur_sec,
                                "view_count": 0,
                                "url": f"https://www.youtube.com/watch?v={vid_id}",
                                "thumbnail": f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg",
                            }
                        )
                        if len(results) >= max_n:
                            break
                    if len(results) >= max_n:
                        break
        except Exception:
            pass

    return results[:max_n]


def fetch_kick_clips(
    channel: str = "",
    sort: str = "view",
    time_range: str = "week",
    limit: int = 12,
) -> List[Dict[str, Any]]:
    """Fetch trending or channel clips from Kick public v2 API."""
    clean_slug = re.sub(r"[^a-zA-Z0-9_-]", "", (channel or "").strip().lower())
    clean_sort = sort if sort in {"view", "date"} else "view"
    clean_time = time_range if time_range in {"day", "week", "month", "all"} else "week"
    max_n = max(1, min(20, int(limit or 12)))

    if clean_slug:
        api_url = f"https://kick.com/api/v2/channels/{clean_slug}/clips?cursor=0&sort={clean_sort}&time={clean_time}"
    else:
        api_url = f"https://kick.com/api/v2/clips?cursor=0&sort={clean_sort}&time={clean_time}"

    req = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))

    raw_clips = data.get("clips") or []
    items: List[Dict[str, Any]] = []
    _mature_re = re.compile(r"\b(teta|tetas|desnud|porn|xxx|culo|verga|pene)\b", re.IGNORECASE)
    for c in raw_clips:
        if c.get("is_mature"):
            continue
        clip_id = str(c.get("id") or "")
        clip_url = str(c.get("clip_url") or c.get("video_url") or "").strip()
        if not clip_id or not clip_url:
            continue
        raw_title = str(c.get("title") or "")
        if _mature_re.search(raw_title):
            continue
        ch = c.get("channel") or {}
        ch_slug = str(ch.get("slug") or clean_slug or "kick")
        ch_name = str(ch.get("username") or ch_slug)
        cat = c.get("category") or {}
        items.append(
            {
                "id": clip_id,
                "platform": "kick",
                "title": raw_title or f"Clip de {ch_name}",
                "url": clip_url,
                "webpage_url": f"https://kick.com/{ch_slug}/clips/{clip_id}",
                "thumbnail": str(c.get("thumbnail_url") or ""),
                "duration": float(c.get("duration") or 0),
                "views": int(c.get("view_count") or c.get("views") or 0),
                "channel": ch_name,
                "channel_slug": ch_slug,
                "category": str(cat.get("name") or ""),
            }
        )
        if len(items) >= max_n:
            break
    items.sort(key=lambda x: int(x.get("views") or 0), reverse=True)
    return items[:max_n]


def fetch_twitch_clips(
    base_dir: Path,
    channel: str = "",
    time_range: str = "7d",
    limit: int = 12,
) -> List[Dict[str, Any]]:
    """Fetch top Twitch clips for a channel (or curated top creators) sorted by views using flat yt-dlp."""
    from concurrent.futures import ThreadPoolExecutor

    ytdlp = get_ytdlp_exe(base_dir)
    clean_slug = re.sub(r"[^a-zA-Z0-9_]", "", (channel or "").strip().lower())
    clean_range = {"day": "24h", "24h": "24h", "week": "7d", "7d": "7d", "month": "30d", "30d": "30d", "all": "all"}.get(
        (time_range or "7d").lower(), "7d"
    )
    max_n = max(1, min(20, int(limit or 12)))
    targets = [clean_slug] if clean_slug else ["ibai", "kaicenat", "auronplay", "illojuan", "elxokas", "rubius", "ishowspeed"]
    per_ch = max_n if len(targets) == 1 else max(3, (max_n + len(targets) - 1) // len(targets) + 1)

    def _pull_ch(ch: str) -> List[Dict[str, Any]]:
        clip_list_url = f"https://www.twitch.tv/{ch}/clips?filter=clips&range={clean_range}"
        cmd = [
            ytdlp,
            "--flat-playlist",
            "--dump-single-json",
            "--playlist-end",
            str(per_ch),
            "--",
            clip_list_url,
        ]
        ch_items: List[Dict[str, Any]] = []
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            if res.returncode != 0 or not res.stdout.strip():
                return ch_items
            data = json.loads(res.stdout)
            for entry in data.get("entries") or []:
                u = str(entry.get("url") or entry.get("webpage_url") or "").strip()
                cid = str(entry.get("id") or u)
                if not u:
                    continue
                ch_items.append(
                    {
                        "id": cid,
                        "platform": "twitch",
                        "title": str(entry.get("title") or f"Clip de {ch}"),
                        "url": u,
                        "webpage_url": u,
                        "thumbnail": str(entry.get("thumbnail") or ""),
                        "duration": float(entry.get("duration") or 0),
                        "views": int(entry.get("view_count") or 0),
                        "channel": ch,
                        "channel_slug": ch,
                        "category": "Twitch",
                    }
                )
        except Exception:
            pass
        return ch_items

    items: List[Dict[str, Any]] = []
    seen = set()
    with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
        for ch_list in pool.map(_pull_ch, targets):
            for it in ch_list:
                if it["id"] in seen:
                    continue
                seen.add(it["id"])
                items.append(it)

    items.sort(key=lambda x: int(x.get("views") or 0), reverse=True)
    return items[:max_n]


_KICK_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json",
}
_KICK_RESERVED_SLUGS = {
    "categories",
    "browse",
    "clips",
    "videos",
    "about",
    "terms",
    "privacy",
    "api",
    "stream",
    "following",
    "search",
}


def extract_kick_channel_slug(url: str) -> str:
    """Return lowercase channel slug if URL points to a Kick channel root (e.g. kick.com/westcol), else ''."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if host not in {"kick.com", "www.kick.com"}:
        return ""
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) != 1:
        return ""
    slug = parts[0].lower()
    if slug in _KICK_RESERVED_SLUGS or not re.match(r"^[a-z0-9_-]{2,40}$", slug):
        return ""
    return slug


def _pick_hls_variant_url(master_url: str, playlist_txt: str) -> str:
    """Pick the best <=720p media playlist URL from an HLS master playlist."""
    if "#EXT-X-STREAM-INF" not in playlist_txt:
        return validate_public_http_url(master_url)
    variants: List[tuple[int, str]] = []
    lines = playlist_txt.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("#EXT-X-STREAM-INF"):
            res_m = re.search(r"RESOLUTION=\d+x(\d+)", ln)
            h_px = int(res_m.group(1)) if res_m else 720
            for j in range(i + 1, min(i + 4, len(lines))):
                cand = lines[j].strip()
                if cand and not cand.startswith("#"):
                    variants.append((h_px, urljoin(master_url, cand)))
                    break
    if not variants:
        return validate_public_http_url(master_url)
    under720 = [v for v in variants if v[0] <= 720]
    chosen = max(under720, key=lambda x: x[0]) if under720 else min(variants, key=lambda x: x[0])
    return validate_public_http_url(chosen[1])


def _kick_get_json(url: str, timeout: int = 10) -> Any:
    req = urllib.request.Request(url, headers=_KICK_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def resolve_kick_channel_live(channel_slug: str, include_duration: bool = False) -> Dict[str, Any]:
    """Inspect a Kick channel for active livestream status, active live DVR .m3u8, playback fallback, and latest VOD."""
    slug = re.sub(r"[^a-zA-Z0-9_-]", "", (channel_slug or "").strip().lower())
    if not slug:
        raise ValueError("Canal de Kick inválido")

    ch_data: Dict[str, Any] = {}
    try:
        ch_data = _kick_get_json(f"https://kick.com/api/v2/channels/{slug}", timeout=10) or {}
    except Exception:
        ch_data = {}

    ls = ch_data.get("livestream") if isinstance(ch_data, dict) else None
    is_live = bool(isinstance(ls, dict) and ls.get("is_live", True))
    playback_url = str(ch_data.get("playback_url") or "").strip() if isinstance(ch_data, dict) else ""
    thumb_ls = ls.get("thumbnail") if isinstance(ls, dict) else None
    thumb_url = thumb_ls.get("url", "") if isinstance(thumb_ls, dict) else str(thumb_ls or "")
    cats = (ls.get("categories") or []) if isinstance(ls, dict) else []
    cat_name = str(cats[0].get("name") or "") if cats and isinstance(cats[0], dict) else ""
    viewers = int(ls.get("viewer_count") or 0) if isinstance(ls, dict) else 0
    live_title = str(ls.get("session_title") or f"Directo de {slug}") if isinstance(ls, dict) else ""

    rows: List[Dict[str, Any]] = []
    try:
        v_raw = _kick_get_json(f"https://kick.com/api/v2/channels/{slug}/videos", timeout=10)
        rows = v_raw if isinstance(v_raw, list) else (v_raw.get("data") or [])
    except Exception:
        rows = []

    live_vod_m3u8 = ""
    latest_vod_m3u8 = ""
    latest_vod_title = ""
    latest_vod_dur = 0.0
    for v in rows:
        if not isinstance(v, dict):
            continue
        src = str(v.get("source") or "").strip()
        uuid_str = str((v.get("video") or {}).get("uuid") or v.get("uuid") or "").strip()
        vod_target = src or (f"https://kick.com/{slug}/videos/{uuid_str}" if uuid_str else "")
        if not vod_target:
            continue
        v_live = bool(v.get("is_live") or (v.get("livestream") or {}).get("is_live"))
        if v_live and not live_vod_m3u8:
            live_vod_m3u8 = vod_target
            if not live_title:
                live_title = str(v.get("session_title") or f"Directo de {slug}")
            if not thumb_url:
                tobj = v.get("thumbnail")
                thumb_url = tobj.get("src", "") if isinstance(tobj, dict) else str(tobj or "")
        if not latest_vod_m3u8:
            latest_vod_m3u8 = vod_target
            latest_vod_title = str(v.get("session_title") or f"Repetición de {slug}")
            dms = float(v.get("duration") or 0)
            latest_vod_dur = round(dms / 1000.0, 1) if dms > 10000 else dms
            if not thumb_url:
                tobj = v.get("thumbnail")
                thumb_url = tobj.get("src", "") if isinstance(tobj, dict) else str(tobj or "")

    # Sometimes Kick attaches the active live video slightly after stream start without the nested flag on /videos
    if is_live and not live_vod_m3u8 and rows and isinstance(rows[0], dict):
        first_src = str(rows[0].get("source") or "").strip()
        first_uuid = str((rows[0].get("video") or {}).get("uuid") or rows[0].get("uuid") or "").strip()
        first_target = first_src or (f"https://kick.com/{slug}/videos/{first_uuid}" if first_uuid else "")
        first_dur = float(rows[0].get("duration") or 0)
        if first_target and first_dur <= 0:
            live_vod_m3u8 = first_target

    aired_dur = 0.0
    if include_duration and live_vod_m3u8:
        try:
            manifest_u = live_vod_m3u8
            if ".m3u8" not in manifest_u.lower():
                r_yt = subprocess.run(
                    ["yt-dlp", "-g", "-f", "best[height<=720]/best", "--no-playlist", "--", manifest_u],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=14,
                )
                lns = [ln.strip() for ln in (r_yt.stdout or "").splitlines() if ln.strip().startswith("http")]
                if lns:
                    manifest_u = validate_public_http_url(lns[0])
            if ".m3u8" in manifest_u.lower():
                master_txt = urllib.request.urlopen(
                    urllib.request.Request(manifest_u, headers={"User-Agent": _KICK_HEADERS["User-Agent"]}),
                    timeout=8,
                ).read().decode("utf-8", errors="replace")
                media_u = _pick_hls_variant_url(manifest_u, master_txt)
                media_txt = urllib.request.urlopen(
                    urllib.request.Request(media_u, headers={"User-Agent": _KICK_HEADERS["User-Agent"]}),
                    timeout=8,
                ).read().decode("utf-8", errors="replace")
                aired_dur = round(
                    sum(float(ln.split(":", 1)[1].split(",", 1)[0]) for ln in media_txt.splitlines() if ln.startswith("#EXTINF:")),
                    1,
                )
        except Exception:
            aired_dur = 0.0

    return {
        "channel": slug,
        "is_live": is_live,
        "title": (live_title if is_live else latest_vod_title) or f"Directo de {slug}",
        "viewers": viewers,
        "category": cat_name,
        "thumbnail": thumb_url,
        "live_vod_m3u8": live_vod_m3u8,
        "playback_url": playback_url,
        "latest_vod_m3u8": latest_vod_m3u8,
        "latest_vod_title": latest_vod_title,
        "latest_vod_dur": latest_vod_dur,
        "aired_duration_sec": aired_dur,
        "webpage_url": f"https://kick.com/{slug}",
    }


def fetch_kick_live_streams(channel: str = "", limit: int = 12) -> List[Dict[str, Any]]:
    """Fetch currently broadcasting live streams on Kick ready to clip in real time."""
    clean_slug = re.sub(r"[^a-zA-Z0-9_-]", "", (channel or "").strip().lower())
    max_n = max(1, min(20, int(limit or 12)))
    if clean_slug:
        info = resolve_kick_channel_live(clean_slug, include_duration=True)
        if not info.get("is_live"):
            return []
        return [
            {
                "id": f"live_{clean_slug}",
                "platform": "kick",
                "is_vod": True,
                "is_live": True,
                "title": info["title"],
                "url": info["webpage_url"],
                "webpage_url": info["webpage_url"],
                "thumbnail": info["thumbnail"],
                "duration": info["aired_duration_sec"] or 0.0,
                "views": info["viewers"],
                "channel": clean_slug,
                "channel_slug": clean_slug,
                "category": f"🔴 EN DIRECTO{(' • ' + info['category']) if info.get('category') else ''}",
            }
        ]

    items: List[Dict[str, Any]] = []
    seen = set()
    for lang in ("es", "en"):
        try:
            data = _kick_get_json(f"https://kick.com/stream/featured-livestreams/{lang}", timeout=10)
            rows = (data.get("data") or []) if isinstance(data, dict) else []
            for it in rows:
                ch_obj = it.get("channel") or {}
                slug = str(ch_obj.get("slug") or "").strip().lower()
                if not slug or slug in seen or not it.get("is_live", True):
                    continue
                seen.add(slug)
                tobj = it.get("thumbnail")
                thumb_url = tobj.get("src", "") if isinstance(tobj, dict) else str(tobj or "")
                cats = it.get("categories") or []
                cat_name = str(cats[0].get("name") or "") if cats and isinstance(cats[0], dict) else ""
                items.append(
                    {
                        "id": f"live_{it.get('id') or slug}",
                        "platform": "kick",
                        "is_vod": True,
                        "is_live": True,
                        "title": str(it.get("session_title") or f"Directo de {slug}"),
                        "url": f"https://kick.com/{slug}",
                        "webpage_url": f"https://kick.com/{slug}",
                        "thumbnail": thumb_url,
                        "duration": 0.0,
                        "views": int(it.get("viewer_count") or it.get("viewers") or 0),
                        "channel": slug,
                        "channel_slug": slug,
                        "category": f"🔴 EN DIRECTO{(' • ' + cat_name) if cat_name else ''}",
                    }
                )
                if len(items) >= max_n:
                    return items
        except Exception:
            continue
    return items[:max_n]


def fetch_kick_videos(
    channel: str = "",
    limit: int = 12,
) -> List[Dict[str, Any]]:
    """Fetch long stream VOD replays from Kick public API."""
    clean_slug = re.sub(r"[^a-zA-Z0-9_-]", "", (channel or "").strip().lower())
    targets = [clean_slug] if clean_slug else ["westcol", "mrstiven", "elspreen"]
    max_n = max(1, min(20, int(limit or 12)))
    per_ch = max_n if len(targets) == 1 else max(3, max_n // len(targets) + 1)

    items: List[Dict[str, Any]] = []
    seen = set()
    for ch in targets:
        api_url = f"https://kick.com/api/v2/channels/{ch}/videos"
        try:
            req = urllib.request.Request(
                api_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = json.loads(resp.read().decode("utf-8", errors="replace"))
            rows = raw if isinstance(raw, list) else (raw.get("data") or [])
            for v in rows:
                vid = str(v.get("id") or "")
                uuid_str = str((v.get("video") or {}).get("uuid") or v.get("uuid") or "").strip()
                src_m3u8 = str(v.get("source") or "").strip()
                is_live_row = bool(v.get("is_live") or (v.get("livestream") or {}).get("is_live"))
                vod_target = (
                    f"https://kick.com/{ch}"
                    if is_live_row
                    else (src_m3u8 or (f"https://kick.com/{ch}/videos/{uuid_str}" if uuid_str else ""))
                )
                if not vod_target or vid in seen:
                    continue
                seen.add(vid)
                dur_ms = float(v.get("duration") or 0)
                dur_sec = round(dur_ms / 1000.0, 1) if dur_ms > 10000 else dur_ms
                thumb_obj = v.get("thumbnail")
                thumb_url = thumb_obj.get("src", "") if isinstance(thumb_obj, dict) else str(thumb_obj or "")
                items.append(
                    {
                        "id": vid,
                        "platform": "kick",
                        "is_vod": True,
                        "is_live": is_live_row,
                        "title": str(v.get("session_title") or f"Repetición de {ch}"),
                        "url": vod_target,
                        "webpage_url": (f"https://kick.com/{ch}" if is_live_row else f"https://kick.com/{ch}/videos/{uuid_str}"),
                        "thumbnail": thumb_url,
                        "duration": dur_sec,
                        "views": int(v.get("views") or 0),
                        "channel": ch,
                        "channel_slug": ch,
                        "category": ("🔴 EN DIRECTO" if is_live_row else "VOD Stream"),
                    }
                )
                if len(items) >= max_n or len([i for i in items if i["channel_slug"] == ch]) >= per_ch:
                    break
        except Exception:
            continue
    return items[:max_n]


def fetch_twitch_vods(
    base_dir: Path,
    channel: str = "",
    limit: int = 12,
) -> List[Dict[str, Any]]:
    """Fetch long stream archive VODs from Twitch using flat yt-dlp."""
    ytdlp = get_ytdlp_exe(base_dir)
    clean_slug = re.sub(r"[^a-zA-Z0-9_]", "", (channel or "").strip().lower())
    targets = [clean_slug] if clean_slug else ["elxokas", "kaicenat", "rubius"]
    max_n = max(1, min(20, int(limit or 12)))
    per_ch = max_n if len(targets) == 1 else max(2, max_n // len(targets) + 1)

    items: List[Dict[str, Any]] = []
    seen = set()
    for ch in targets:
        vod_list_url = f"https://www.twitch.tv/{ch}/videos?filter=archives&sort=time"
        cmd = [
            ytdlp,
            "--flat-playlist",
            "--dump-single-json",
            "--playlist-end",
            str(per_ch),
            "--",
            vod_list_url,
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=22)
            if res.returncode != 0 or not res.stdout.strip():
                continue
            data = json.loads(res.stdout)
            for entry in data.get("entries") or []:
                u = str(entry.get("url") or entry.get("webpage_url") or "").strip()
                vid = str(entry.get("id") or u)
                if not u or vid in seen:
                    continue
                seen.add(vid)
                items.append(
                    {
                        "id": vid,
                        "platform": "twitch",
                        "is_vod": True,
                        "title": str(entry.get("title") or f"Stream completo de {ch}"),
                        "url": u,
                        "webpage_url": u,
                        "thumbnail": str(entry.get("thumbnail") or ""),
                        "duration": float(entry.get("duration") or 0),
                        "views": int(entry.get("view_count") or 0),
                        "channel": ch,
                        "channel_slug": ch,
                        "category": "VOD Stream",
                    }
                )
        except Exception:
            continue
    return items[:max_n]


def is_long_vod_url(url: str) -> bool:
    """Detect Twitch/Kick VOD replays, active Kick live channels, or HLS playlists suitable for fast segment slicing."""
    low = (url or "").strip().lower()
    if not low:
        return False
    if ".m3u8" in low and ("kick.com" in low or "cloudfront.net" in low or "ttvnw.net" in low):
        return True
    if "twitch.tv/videos/" in low:
        return True
    if re.search(r"kick\.com/[^/]+/videos/", low):
        return True
    if extract_kick_channel_slug(url):
        return True
    return False


def _resolve_vod_hls_url(
    base_dir: Path,
    url: str,
    cookies_file: Optional[Path] = None,
) -> tuple[str, str, bool, str]:
    """Return (m3u8_media_url, vod_title, is_active_live, fallback_playback_url) for Kick/Twitch live or VOD."""
    safe_url = validate_public_http_url(url)
    vod_title = ""
    is_active_live = False
    fallback_playback = ""

    # Live or offline Kick channel root URL (e.g. https://kick.com/westcol)
    ch_live_slug = extract_kick_channel_slug(safe_url)
    if ch_live_slug:
        ch_info = resolve_kick_channel_live(ch_live_slug, include_duration=False)
        vod_title = str(ch_info.get("title") or f"Directo de {ch_live_slug}")
        if ch_info.get("is_live"):
            is_active_live = True
            fallback_playback = str(ch_info.get("playback_url") or "").strip()
            live_m3u8 = str(ch_info.get("live_vod_m3u8") or "").strip()
            if live_m3u8:
                safe_url = validate_public_http_url(live_m3u8)
            elif fallback_playback:
                return "", vod_title, True, validate_public_http_url(fallback_playback)
            else:
                raise RuntimeError(f"{ch_live_slug} está en directo pero su transmisión es privada o no accesible.")
        else:
            latest_m3u8 = str(ch_info.get("latest_vod_m3u8") or "").strip()
            if latest_m3u8:
                safe_url = validate_public_http_url(latest_m3u8)
                vod_title = str(ch_info.get("latest_vod_title") or vod_title)
            else:
                raise RuntimeError(f"El canal {ch_live_slug} no está en directo ahora ni tiene repeticiones públicas.")

    # Kick webpage VOD URL -> resolve source m3u8 via Kick v2 API if possible
    kick_m = re.search(r"kick\.com/([a-zA-Z0-9_-]+)/videos/([a-zA-Z0-9-]+)", safe_url)
    if kick_m:
        ch_slug, vod_uuid = kick_m.group(1).lower(), kick_m.group(2)
        try:
            raw = _kick_get_json(f"https://kick.com/api/v2/channels/{ch_slug}/videos", timeout=10)
            rows = raw if isinstance(raw, list) else (raw.get("data") or [])
            for v in rows:
                v_uuid = str((v.get("video") or {}).get("uuid") or v.get("uuid") or v.get("id") or "")
                if vod_uuid == v_uuid or vod_uuid == str(v.get("id") or ""):
                    src = str(v.get("source") or "").strip()
                    if src:
                        safe_url = validate_public_http_url(src)
                        vod_title = str(v.get("session_title") or "")
                        is_active_live = bool(v.get("is_live") or (v.get("livestream") or {}).get("is_live"))
                        break
        except Exception:
            pass

    if ".m3u8" not in safe_url.lower():
        ytdlp = get_ytdlp_exe(base_dir)
        with tempfile.TemporaryDirectory(prefix="vodurl_") as ctmp:
            snap = _snapshot_cookies_file(base_dir, cookies_file, ctmp)
            cmd = [
                ytdlp,
                *_ytdlp_cookie_args(base_dir, cookies_file=snap),
                "-g",
                "-f",
                "best[height<=720]/best",
                "--no-playlist",
                "--",
                safe_url,
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25)
            lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip().startswith("http")]
            if not lines:
                if is_active_live and fallback_playback:
                    return "", vod_title, True, validate_public_http_url(fallback_playback)
                raise RuntimeError("No se pudo abrir la repetición del stream (revisa que el VOD siga público).")
            safe_url = validate_public_http_url(lines[0])

    # Fetch playlist; if master playlist, pick best <=720p stream
    req = urllib.request.Request(safe_url, headers={"User-Agent": _KICK_HEADERS["User-Agent"]})
    txt = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", errors="replace")
    safe_url = _pick_hls_variant_url(safe_url, txt)
    return safe_url, vod_title, is_active_live, fallback_playback


def _score_ts_audio_excitement(ffmpeg: str, raw_ts: Path) -> float:
    """Measure vocal/reaction loudness and peak dynamics of a short HLS scout chunk (~0.15s CPU)."""
    try:
        import numpy as np

        proc = subprocess.run(
            [ffmpeg, "-y", "-i", str(raw_ts), "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"],
            capture_output=True,
            timeout=10,
        )
        pcm = proc.stdout or b""
        if len(pcm) < 3200:
            return 0.0
        arr = np.frombuffer(pcm[: len(pcm) - (len(pcm) % 2)], dtype=np.int16).astype(np.float32) / 32768.0
        win = 1600  # 100ms frames
        n_frames = len(arr) // win
        if n_frames < 5:
            return float(np.sqrt(np.mean(arr * arr)))
        frames = arr[: n_frames * win].reshape(n_frames, win)
        rms_f = np.sqrt(np.mean(frames * frames, axis=1))
        med = float(np.median(rms_f))
        p90 = float(np.percentile(rms_f, 90))
        mean_e = float(np.mean(rms_f))
        active_ratio = float(np.mean(rms_f > 0.035))
        return round(mean_e * 1.4 + p90 * 1.6 + max(0.0, p90 - med) * 2.0 + active_ratio * 0.25, 4)
    except Exception:
        return 0.0


def _download_hls_segments_to_mp4(
    ffmpeg: str,
    chosen_urls: List[str],
    init_bytes: bytes,
    out_path: Path,
) -> bool:
    """Concatenate validated HLS .ts segments into an MP4 without re-encoding."""
    with tempfile.TemporaryDirectory(prefix="vodslice_") as td:
        raw_bin = Path(td) / "raw.ts"
        with raw_bin.open("wb") as fp:
            if init_bytes:
                fp.write(init_bytes)
            for seg_u in chosen_urls:
                validate_public_http_url(seg_u)
                fp.write(
                    urllib.request.urlopen(
                        urllib.request.Request(seg_u, headers={"User-Agent": _KICK_HEADERS["User-Agent"]}),
                        timeout=15,
                    ).read()
                )
        proc = subprocess.run(
            [ffmpeg, "-y", "-i", str(raw_bin), "-c", "copy", str(out_path)],
            capture_output=True,
            timeout=30,
        )
        return proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 20000


def download_vod_slices(
    base_dir: Path,
    url: str,
    dest_dir: Path,
    num_slices: int = 4,
    clip_len: float = 24.0,
    vod_start_sec: Optional[float] = None,
    vod_end_sec: Optional[float] = None,
    cookies_file: Optional[Path] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> Dict[str, Any]:
    """Slice N small ~55s peak-excitement windows from an active Kick live stream or long VOD replay."""
    m3u8_url, vod_title, is_active_live, fallback_playback = _resolve_vod_hls_url(
        base_dir, url, cookies_file=cookies_file
    )
    dest_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = get_ffmpeg_exe()

    # Fallback when an active Kick live stream has DVR/VOD disabled: capture real-time buffer via playback_url
    if not m3u8_url and fallback_playback:
        cap_sec = max(45, min(110, int(float(clip_len) * 2.4)))
        if progress_cb:
            progress_cb(12.0, f"🔴 Directo sin DVR: grabando {cap_sec}s en vivo desde la transmisión...")
        cap = capture_live_stream_chunk(
            base_dir=base_dir,
            stream_url=fallback_playback,
            dest_dir=dest_dir,
            duration_sec=cap_sec,
            progress_cb=progress_cb,
            cookies_file=cookies_file,
        )
        return {
            "slices": [{"path": cap["path"], "vod_offset_sec": 0.0}],
            "total_duration": float(cap_sec),
            "vod_title": vod_title or cap.get("title") or "Directo en vivo",
            "requested": int(num_slices),
            "max_possible": 1,
            "is_active_live": True,
        }

    req = urllib.request.Request(m3u8_url, headers={"User-Agent": _KICK_HEADERS["User-Agent"]})
    txt = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", errors="replace")

    segs: List[tuple[float, float, str]] = []
    cur_t = 0.0
    cur_dur = 0.0
    map_uri = ""
    for line in txt.splitlines():
        s = line.strip()
        if s.startswith("#EXT-X-MAP:"):
            mm = re.search(r'URI="([^"]+)"', s)
            if mm:
                map_uri = validate_public_http_url(urljoin(m3u8_url, mm.group(1)))
        elif s.startswith("#EXTINF:"):
            try:
                cur_dur = float(s.split(":", 1)[1].split(",", 1)[0])
            except ValueError:
                cur_dur = 6.0
        elif s and not s.startswith("#"):
            seg_url = urljoin(m3u8_url, s)
            segs.append((cur_t, cur_t + cur_dur, seg_url))
            cur_t += cur_dur

    total_dur = cur_t
    if not segs or total_dur < 10.0:
        raise RuntimeError("El directo o repetición aún no tiene segmentos suficientes (mínimo 10s).")

    # For active live streams, stay 8s clear of the live edge; default to recent 90 min on multi-hour marathons
    live_edge = max(15.0, total_dur - 8.0) if (is_active_live and total_dur > 45.0) else total_dur
    if vod_start_sec is not None:
        r_start = max(0.0, float(vod_start_sec))
    elif is_active_live and total_dur > 5400.0:
        r_start = max(0.0, live_edge - 5400.0)
    else:
        r_start = min(live_edge * 0.06, max(0.0, live_edge - 35.0))

    r_end = (
        min(live_edge, float(vod_end_sec))
        if (vod_end_sec is not None and float(vod_end_sec) > r_start + 15.0)
        else (live_edge if is_active_live else max(r_start + 20.0, total_dur * 0.95))
    )
    span = max(15.0, r_end - r_start)

    win_len = max(45.0, min(75.0, float(clip_len) * 2.2))
    req_n = max(1, min(10, int(num_slices)))
    max_possible = min(10, max(1, int(span // max(20.0, win_len * 0.65))))
    actual_n = min(req_n, max_possible)

    init_bytes = (
        urllib.request.urlopen(
            urllib.request.Request(map_uri, headers={"User-Agent": _KICK_HEADERS["User-Agent"]}),
            timeout=12,
        ).read()
        if map_uri
        else b""
    )

    # 2-Stage Excitement Scout: sample short ~10s audio probes across the stream to pick hottest moments
    if actual_n == 1 and span < 120.0:
        selected_centers = [r_start + span * 0.5]
    else:
        num_cands = min(12, max(actual_n * 2, 6)) if span >= 120.0 else actual_n
        c_step = span / max(1, num_cands)
        cand_centers = [r_start + c_step * (i + 0.5) for i in range(num_cands)]
        if num_cands > actual_n:
            scored: List[tuple[float, float]] = []
            with tempfile.TemporaryDirectory(prefix="live_scout_") as sc_td:
                for c_idx, c_sec in enumerate(cand_centers):
                    if progress_cb:
                        tag = "del directo en vivo" if is_active_live else "del stream"
                        progress_cb(
                            8.0 + (c_idx / max(1, len(cand_centers))) * 10.0,
                            f"Analizando mejores picos {tag} ({c_idx + 1}/{len(cand_centers)})...",
                        )
                    probe_urls = [u for st, en, u in segs if en > (c_sec - 5.0) and st < (c_sec + 6.0)][:2]
                    if not probe_urls:
                        scored.append((0.0, c_sec))
                        continue
                    try:
                        p_bin = Path(sc_td) / f"p_{c_idx}.ts"
                        with p_bin.open("wb") as fp:
                            if init_bytes:
                                fp.write(init_bytes)
                            for pu in probe_urls:
                                validate_public_http_url(pu)
                                fp.write(
                                    urllib.request.urlopen(
                                        urllib.request.Request(pu, headers={"User-Agent": _KICK_HEADERS["User-Agent"]}),
                                        timeout=10,
                                    ).read()
                                )
                        sc = _score_ts_audio_excitement(ffmpeg, p_bin)
                        scored.append((sc, c_sec))
                    except Exception:
                        scored.append((0.0, c_sec))
            scored.sort(key=lambda x: x[0], reverse=True)
            selected_centers = sorted([c for _, c in scored[:actual_n]])
        else:
            selected_centers = cand_centers

    slices: List[Dict[str, Any]] = []
    for idx, center in enumerate(selected_centers):
        if progress_cb:
            live_lbl = "🔴 directo" if is_active_live else "stream"
            progress_cb(
                18.0 + (idx / max(1, len(selected_centers))) * 14.0,
                f"Extrayendo mejor tramo {idx + 1}/{len(selected_centers)} ({live_lbl} min {int(center // 60)})...",
            )
        w_start = max(0.0, center - win_len * 0.5)
        w_end = min(live_edge, w_start + win_len)
        chosen = [u for st, en, u in segs if en > w_start and st < w_end]
        if not chosen:
            continue
        out_path = dest_dir / f"vod_slice_{idx + 1}_{uuid.uuid4().hex[:6]}.mp4"
        try:
            if _download_hls_segments_to_mp4(ffmpeg, chosen, init_bytes, out_path):
                slices.append({"path": out_path, "vod_offset_sec": round(w_start, 1)})
            else:
                out_path.unlink(missing_ok=True)
        except Exception:
            out_path.unlink(missing_ok=True)

    return {
        "slices": slices,
        "total_duration": round(total_dur, 1),
        "vod_title": vod_title,
        "requested": req_n,
        "max_possible": max_possible,
        "is_active_live": is_active_live,
    }


def fetch_featured_viral_clips(base_dir: Path, limit: int = 12) -> List[Dict[str, Any]]:
    """Fetch top most-viewed viral clips across Kick (global + top creators) and Twitch (top streamers)."""
    from concurrent.futures import ThreadPoolExecutor

    def _safe_tw(ch: str, tr: str = "7d") -> List[Dict[str, Any]]:
        try:
            return fetch_twitch_clips(base_dir, channel=ch, time_range=tr, limit=4)
        except Exception:
            return []

    def _safe_kick(ch: str, tr: str = "week", lim: int = 6) -> List[Dict[str, Any]]:
        try:
            return fetch_kick_clips(channel=ch, sort="view", time_range=tr, limit=lim)
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [
            pool.submit(_safe_kick, "", "week", 8),         # Kick global most-viewed
            pool.submit(_safe_kick, "westcol", "month", 4),
            pool.submit(_safe_kick, "mrstiven", "month", 3),
            pool.submit(_safe_tw, "ibai", "30d"),
            pool.submit(_safe_tw, "kaicenat", "30d"),
            pool.submit(_safe_tw, "auronplay", "30d"),
            pool.submit(_safe_tw, "illojuan", "30d"),
            pool.submit(_safe_tw, "elxokas", "30d"),
            pool.submit(_safe_tw, "ishowspeed", "30d"),
        ]
        all_items: List[Dict[str, Any]] = []
        for f in futures:
            all_items.extend(f.result())

    seen = set()
    unique: List[Dict[str, Any]] = []
    for it in all_items:
        uid = f"{it.get('platform')}:{it.get('id')}"
        if uid in seen:
            continue
        seen.add(uid)
        unique.append(it)

    # Sort globally by highest views first! Keep <= 2 clips per creator so top 12 showcases Kick + Twitch diversity
    unique.sort(key=lambda x: int(x.get("views") or 0), reverse=True)
    out: List[Dict[str, Any]] = []
    ch_counts: Dict[str, int] = {}
    overflow: List[Dict[str, Any]] = []
    for it in unique:
        ch_key = str(it.get("channel_slug") or it.get("channel") or "other").lower()
        cnt = ch_counts.get(ch_key, 0)
        if cnt < 2:
            ch_counts[ch_key] = cnt + 1
            out.append(it)
            if len(out) >= limit:
                return out
        else:
            overflow.append(it)

    for it in overflow:
        if len(out) >= limit:
            break
        out.append(it)
    return out[:limit]


def _ytdlp_cookie_args(base_dir: Path, cookies_file: Optional[Path] = None) -> List[str]:
    args: List[str] = []
    if shutil.which("deno"):
        args.extend(["--js-runtimes", "deno"])
    elif shutil.which("node"):
        args.extend(["--js-runtimes", "node"])
    cf = cookies_file if cookies_file is not None else (base_dir / "workspace_data" / "credentials" / "cookies.txt")
    try:
        if cf and cf.exists() and cf.stat().st_size > 10:
            args.extend(["--cookies", str(cf)])
    except OSError:
        pass
    return args


def _snapshot_cookies_file(base_dir: Path, cookies_file: Optional[Path], tmp_dir: str) -> Optional[Path]:
    """Copy cookies.txt into a temp directory so yt-dlp's cookiejar writeback never strips LOGIN_INFO."""
    cf = cookies_file if cookies_file is not None else (base_dir / "workspace_data" / "credentials" / "cookies.txt")
    try:
        if cf and cf.exists() and cf.stat().st_size > 10:
            snap = Path(tmp_dir) / "cookies.txt"
            shutil.copyfile(cf, snap)
            return snap
    except OSError:
        pass
    return cf


def ensure_browser_h264(video_path: Path, max_dur_sec: float = 240.0) -> Path:
    """Transcode non-H.264 streams (HEVC/AV1/VP9) to H.264 MP4 so browsers never render black frames."""
    if not video_path.exists() or video_path.stat().st_size == 0:
        return video_path
    try:
        ffmpeg = get_ffmpeg_exe()
        ffprobe_bin = shutil.which("ffprobe") or str(Path(ffmpeg).with_name("ffprobe"))
        vcodec = ""
        try:
            pr = subprocess.run(
                [ffprobe_bin, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(video_path)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if pr.returncode == 0 and (pr.stdout or "").strip():
                vcodec = pr.stdout.strip().splitlines()[0].strip().lower()
        except Exception:
            pass
        if not vcodec:
            ip = subprocess.run([ffmpeg, "-hide_banner", "-i", str(video_path)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
            m = re.search(r"Video:\s*([A-Za-z0-9_]+)", ip.stderr or "")
            vcodec = m.group(1).lower() if m else ""
        if not vcodec or vcodec == "h264":
            return video_path
        info = probe_video(video_path)
        dur = float(info.get("duration") or 0.0)
        if dur > max_dur_sec:
            return video_path
        tmp_h264 = video_path.with_name(f".h264_{uuid.uuid4().hex[:6]}.mp4")
        res = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-y", "-i", str(video_path),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(tmp_h264),
            ],
            capture_output=True,
            timeout=240,
        )
        if res.returncode == 0 and tmp_h264.exists() and tmp_h264.stat().st_size > 1000:
            if video_path.suffix.lower() != ".mp4":
                final_mp4 = video_path.with_suffix(".mp4")
                tmp_h264.replace(final_mp4)
                video_path.unlink(missing_ok=True)
                return final_mp4
            tmp_h264.replace(video_path)
            return video_path
        tmp_h264.unlink(missing_ok=True)
    except Exception:
        pass
    return video_path


def download_video_url(
    base_dir: Path,
    url: str,
    dest_dir: Path,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    quality: str = "1080",
    cookies_file: Optional[Path] = None,
    title_hint: Optional[str] = None,
    max_filesize_mb: int = 1000,
    timeout_sec: int = 360,
) -> Path:
    """Download a video (or MP3 audio) from a URL using yt-dlp and return the saved path."""
    ytdlp = get_ytdlp_exe(base_dir)
    ffmpeg_dir = str(Path(get_ffmpeg_exe()).parent)
    url = validate_public_http_url(url)
    dest_dir.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:8]
    clean_hint = re.sub(r"[^A-Za-z0-9_-]+", "_", (title_hint or "").strip()).strip("_")[:55]
    out_template = str(dest_dir / (f"{clean_hint}_{token}.%(ext)s" if clean_hint else f"%(title).70B_{token}.%(ext)s"))

    q = (quality or "1080").lower()
    if q == "audio":
        format_args = ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
        valid_exts = {".mp3", ".m4a", ".wav", ".ogg"}
    elif q == "720":
        format_args = [
            "-f",
            "bestvideo[height<=720][vcodec^=avc]+bestaudio[acodec^=mp4a]/best[height<=720][vcodec^=avc]/bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best",
            "--merge-output-format",
            "mp4",
        ]
        valid_exts = {".mp4", ".mkv", ".webm", ".mov"}
    elif q == "best":
        format_args = [
            "-f",
            "bestvideo[vcodec^=avc]+bestaudio[acodec^=mp4a]/best[vcodec^=avc]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "--merge-output-format",
            "mp4",
        ]
        valid_exts = {".mp4", ".mkv", ".webm", ".mov"}
    else:
        format_args = [
            "-f",
            "bestvideo[height<=1080][vcodec^=avc]+bestaudio[acodec^=mp4a]/best[height<=1080][vcodec^=avc]/bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best",
            "--merge-output-format",
            "mp4",
        ]
        valid_exts = {".mp4", ".mkv", ".webm", ".mov"}

    with tempfile.TemporaryDirectory(prefix="ytcookies_") as cookie_tmp:
        snap_cookies = _snapshot_cookies_file(base_dir, cookies_file, cookie_tmp)
        limit_mb = max(50, int(max_filesize_mb or 1000))
        cmd = [
            ytdlp,
            *_ytdlp_cookie_args(base_dir, cookies_file=snap_cookies),
            "--max-filesize",
            f"{limit_mb}M",
            "--no-live-from-start",
            "--newline",
            "--no-playlist",
            "--ffmpeg-location",
            ffmpeg_dir,
            *format_args,
            "--restrict-filenames",
            "-o",
            out_template,
            "--",
            url,
        ]

        timed_out = False
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        def _on_timeout() -> None:
            nonlocal timed_out
            timed_out = True
            try:
                proc.kill()
            except Exception:
                pass

        timer = threading.Timer(max(30, int(timeout_sec or 360)), _on_timeout)
        timer.daemon = True
        timer.start()

        last_lines: List[str] = []
        try:
            if proc.stdout:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    last_lines.append(line)
                    if len(last_lines) > 20:
                        last_lines.pop(0)
                    pct_match = re.search(r"\[download\]\s+(\d+(?:\.\d+)?)%", line)
                    if pct_match and progress_cb:
                        pct = float(pct_match.group(1))
                        progress_cb(min(95.0, pct * 0.9), f"Descargando video... {pct:.1f}%")
                    elif "[Merger]" in line and progress_cb:
                        progress_cb(95.0, "Combinando video y audio...")

            code = proc.wait()
        finally:
            timer.cancel()

        if timed_out or code != 0:
            for leftover in dest_dir.glob(f"*{token}*"):
                if leftover.is_file() and (".part" in leftover.name or leftover.suffix.lower() not in valid_exts or timed_out):
                    leftover.unlink(missing_ok=True)
        if timed_out:
            raise RuntimeError("La descarga tardó demasiado o era un directo sin fin; usa un enlace de clip/VOD más corto.")
        if code != 0:
            err_blob = " | ".join(last_lines[-5:])
            low = err_blob.lower()
            cf = cookies_file if cookies_file is not None else (base_dir / "workspace_data" / "credentials" / "cookies.txt")
            has_cookies = bool(cf and cf.exists() and cf.stat().st_size > 10)
            if "confirm your age" in low:
                if has_cookies:
                    raise RuntimeError(
                        "YouTube rechazó tus cookies para este video +18 (sesión caducada o falta LOGIN_INFO). Re-exporta en ventana Incógnito o sube el video .mp4 directo."
                    )
                raise RuntimeError(
                    "Video con restricción de edad (+18) en YouTube. Sube tu cookies.txt debajo o sube el video .mp4 directo."
                )
            if "sign in to confirm" in low or "not a bot" in low:
                if has_cookies:
                    raise RuntimeError(
                        "YouTube siguió bloqueando la IP del servidor aunque ya subiste cookies.txt (YouTube bloquea servidores cloud o invalida cookies si dejas la pestaña abierta). Solución 100% segura: sube el video .mp4 directo o usa links de Twitch/Kick."
                    )
                raise RuntimeError(
                    "YouTube pidió verificación anti-bot desde el servidor. Sube tu cookies.txt debajo o sube el video .mp4 directo para clipearlo sin esperas."
                )
            raise RuntimeError("Error descargando video: " + err_blob)

        candidates = sorted(dest_dir.glob(f"*{token}*"), key=lambda p: p.stat().st_mtime, reverse=True)
        files = [p for p in candidates if p.suffix.lower() in valid_exts]
        if not files:
            raise RuntimeError("No se encontró el archivo descargado.")

        saved_file = files[0]
        if q == "audio":
            return saved_file

        video_file = ensure_browser_h264(saved_file)
        # Best-effort subtitles fetch separately so HTTP 429 on subtitles never aborts video download
        try:
            sub_out = str(video_file.with_suffix("")) + ".%(ext)s"
            subprocess.run(
                [
                    ytdlp,
                    *_ytdlp_cookie_args(base_dir, cookies_file=snap_cookies),
                    "--skip-download",
                    "--no-playlist",
                    "--ignore-errors",
                    "--write-auto-subs",
                    "--write-subs",
                    "--sub-langs",
                    "es,en",
                    "--sub-format",
                    "vtt",
                    "-o",
                    sub_out,
                    "--",
                    url,
                ],
                capture_output=True,
                timeout=25,
            )
        except Exception:
            pass

        return video_file


def capture_live_stream_chunk(
    base_dir: Path,
    stream_url: str,
    dest_dir: Path,
    duration_sec: int = 60,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cookies_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """Capture a fixed-duration chunk from a live stream (Twitch, Kick, YouTube Live, or M3U8)."""
    ytdlp = get_ytdlp_exe(base_dir)
    ffmpeg = get_ffmpeg_exe()
    stream_url = validate_public_http_url(stream_url)
    dest_dir.mkdir(parents=True, exist_ok=True)
    duration_sec = max(10, min(600, int(duration_sec)))

    if progress_cb:
        progress_cb(10.0, f"Conectando al stream: {stream_url[:45]}...")

    # Inspect metadata & direct stream URL via yt-dlp
    info_cmd = [
        ytdlp,
        *_ytdlp_cookie_args(base_dir, cookies_file=cookies_file),
        "--dump-json",
        "--no-playlist",
        "--no-warnings",
        "-f",
        "best[height<=1080]/best",
        "--",
        stream_url,
    ]
    proc_info = subprocess.run(
        info_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=35,
    )
    if proc_info.returncode != 0 or not (proc_info.stdout or "").strip():
        raise RuntimeError(f"Stream no disponible o sin conexión: {(proc_info.stderr or '').strip()[:180]}")

    meta = json.loads(proc_info.stdout.splitlines()[0])
    direct_url = meta.get("url")
    if not direct_url:
        req_formats = meta.get("requested_formats") or []
        if req_formats:
            direct_url = req_formats[0].get("url")
    if not direct_url:
        raise RuntimeError("No se pudo obtener la URL directa del stream.")
    direct_url = validate_public_http_url(str(direct_url))

    raw_title = meta.get("title") or meta.get("uploader") or "live_stream"
    safe_title = re.sub(r"[^A-Za-z0-9_-]+", "_", raw_title)[:45].strip("_") or "stream"
    token = uuid.uuid4().hex[:6]
    out_path = dest_dir / f"stream_{safe_title}_{token}.mp4"

    is_twitch = "twitch.tv" in stream_url.lower()
    if progress_cb:
        msg_rec = f"Saltando anuncio inicial de Twitch y grabando {duration_sec}s..." if is_twitch else f"Grabando {duration_sec}s del stream en vivo..."
        progress_cb(35.0, msg_rec)

    cmd = [
        ffmpeg,
        "-y",
        "-i",
        direct_url,
        *(["-ss", "18"] if is_twitch else []),
        "-t",
        str(duration_sec),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "21",
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        "-movflags",
        "+faststart",
        str(out_path),
    ]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=duration_sec + (110 if is_twitch else 90),
    )
    if res.returncode != 0 or not out_path.exists():
        raise RuntimeError(f"Error capturando stream: {(res.stderr or '')[-250:]}")

    if progress_cb:
        progress_cb(100.0, "Stream capturado correctamente")

    return {
        "path": out_path,
        "id": meta.get("id") or token,
        "title": raw_title,
        "is_live": bool(meta.get("is_live", False)),
        "channel": meta.get("uploader") or meta.get("channel") or "Live",
        "url": stream_url,
    }


def detect_highlight_clips(video_path: Path, max_clips: int = 6) -> List[Dict[str, Any]]:
    """Detect scene changes with ffmpeg to suggest candidate GTA 6 clip intervals."""
    info = probe_video(video_path)
    duration = float(info.get("duration") or 0.0)
    if duration <= 3.0:
        return [{"start": 0.0, "end": max(1.0, duration), "label": "Clip completo"}]

    ffmpeg = get_ffmpeg_exe()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-i",
        str(video_path),
        "-an",
        "-vf",
        "fps=2,select='gt(scene,0.32)',showinfo",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    timestamps: List[float] = [0.0]
    for match in re.finditer(r"pts_time:(\d+(?:\.\d+)?)", proc.stderr or ""):
        t = float(match.group(1))
        if t - timestamps[-1] >= 12.0 and t < duration - 4.0:
            timestamps.append(round(t, 2))

    suggestions: List[Dict[str, Any]] = []
    if len(timestamps) <= 1:
        # Evenly spaced highlight chunks of ~22s
        step = max(20.0, duration / max(1, min(max_clips, int(duration // 18) or 1)))
        cur = 0.0
        idx = 1
        while cur < duration - 3.0 and len(suggestions) < max_clips:
            end = min(duration, cur + min(25.0, step))
            if end - cur >= 4.0:
                suggestions.append(
                    {
                        "start": round(cur, 2),
                        "end": round(end, 2),
                        "label": f"Momento #{idx}",
                    }
                )
                idx += 1
            cur += step
        return suggestions

    for idx, start in enumerate(timestamps[:max_clips]):
        next_cut = timestamps[idx + 1] if idx + 1 < len(timestamps) else duration
        clip_len = min(28.0, max(12.0, next_cut - start))
        end = min(duration, start + clip_len)
        if end - start >= 4.0:
            suggestions.append(
                {
                    "start": round(start, 2),
                    "end": round(end, 2),
                    "label": f"Escena clave #{idx + 1}",
                }
            )
    return suggestions


def _hex_to_ass_bgr(hex_color: str, alpha_hex: str = "00") -> str:
    """Convert #RRGGBB to ASS &HAABBGGRR format."""
    cleaned = (hex_color or "#FFFFFF").strip().lstrip("#")
    if len(cleaned) != 6:
        cleaned = "FFFFFF"
    r, g, b = cleaned[0:2], cleaned[2:4], cleaned[4:6]
    return f"&H{alpha_hex}{b.upper()}{g.upper()}{r.upper()}"


def _format_ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    cs = int(round((seconds - int(seconds)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass_text(text: str) -> str:
    # Strip non-BMP emojis & variation selectors that render as missing-glyph squares in Linux Liberation Sans
    clean = "".join(
        ch for ch in (text or "")
        if ord(ch) <= 0xFFFF and ch not in ("\ufe0f", "\ufe0e", "\u200d") and not (0x2600 <= ord(ch) <= 0x27BF)
    )
    clean = re.sub(r"\s{2,}", " ", clean).strip()
    return (
        clean.replace("\\", "\\\\")
        .replace("{", "\\{")
        .replace("}", "\\}")
        .replace("\r\n", "\\N")
        .replace("\n", "\\N")
    )


def analyze_audio_profile(video_path: Path, start: float, end: float) -> Dict[str, Any]:
    """Classify clip audio (pure speech/commentary vs continuous music/song bed) via spectral & temporal energy."""
    default_prof: Dict[str, Any] = {
        "has_music": False,
        "is_music_dominant": False,
        "sustain": 0.0,
        "rms_cv": 1.0,
        "bass_ratio": 0.0,
        "mid_ratio": 0.0,
    }
    ffmpeg = get_ffmpeg_exe()
    dur = max(1.0, min(24.0, float(end) - float(start)))
    try:
        import numpy as np

        proc = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-ss",
                f"{max(0.0, float(start)):.2f}",
                "-t",
                f"{dur:.2f}",
                "-i",
                str(video_path),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "s16le",
                "pipe:1",
            ],
            capture_output=True,
            timeout=18,
        )
        pcm_raw = proc.stdout or b""
        if len(pcm_raw) < 6400:
            return default_prof
        arr = np.frombuffer(pcm_raw[: len(pcm_raw) - (len(pcm_raw) % 2)], dtype=np.int16).astype(np.float32) / 32768.0
        win = 1600  # 100ms analysis frames
        nf = len(arr) // win
        if nf < 8:
            return default_prof
        frames = arr[: nf * win].reshape(nf, win)
        rms = np.sqrt(np.mean(frames * frames, axis=1))
        active = rms[rms > 0.01]
        if active.size < 4:
            return default_prof
        active_med = float(np.median(active))
        sustain = float(np.mean(rms > 0.40 * active_med))
        rms_cv = float(np.std(rms) / (np.mean(rms) + 1e-6))

        spec = np.abs(np.fft.rfft(frames, axis=1))
        freqs = np.fft.rfftfreq(win, 1.0 / 16000.0)
        tot = np.sum(spec * spec, axis=1) + 1e-9
        bass_ratio = float(np.median(np.sum(spec[:, (freqs >= 50) & (freqs < 250)] ** 2, axis=1) / tot))
        mid_ratio = float(np.median(np.sum(spec[:, (freqs >= 250) & (freqs < 3200)] ** 2, axis=1) / tot))

        is_music_dominant = bool(
            (sustain >= 0.90 and rms_cv <= 0.45)
            or (bass_ratio >= 0.25 and sustain >= 0.86 and rms_cv <= 0.50)
        )
        has_music = bool(is_music_dominant or (sustain >= 0.85 and rms_cv <= 0.56))
        return {
            "has_music": has_music,
            "is_music_dominant": is_music_dominant,
            "sustain": round(sustain, 3),
            "rms_cv": round(rms_cv, 3),
            "bass_ratio": round(bass_ratio, 3),
            "mid_ratio": round(mid_ratio, 3),
        }
    except Exception:
        return default_prof


def clip_has_continuous_music(video_path: Path, start: float, end: float) -> bool:
    """Return True when a clip already carries continuous music rather than open speech/game ambience."""
    return bool(analyze_audio_profile(video_path, start, end).get("has_music", False))


def _split_viral_bursts(subtitles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Split subtitle cues into snappy 2-3 word bursts with proportional timestamps."""
    bursts: List[Dict[str, Any]] = []
    for sub in subtitles:
        raw = re.sub(r"\s+", " ", str(sub.get("text") or "")).strip()
        if not raw:
            continue
        s_t = float(sub.get("start", 0.0))
        e_t = float(sub.get("end", s_t + 1.0))
        if e_t <= s_t:
            continue
        words = raw.split()
        if len(words) <= 3:
            bursts.append({"start": s_t, "end": e_t, "text": raw})
            continue
        chunks: List[str] = []
        i = 0
        while i < len(words):
            step = 3 if len(words) - i >= 5 or len(words) - i == 3 else 2
            chunks.append(" ".join(words[i : i + step]))
            i += step
        total_chars = sum(max(1, len(c)) for c in chunks)
        cur_t = s_t
        span = e_t - s_t
        for idx, ch in enumerate(chunks):
            dur_ch = span * (max(1, len(ch)) / total_chars)
            nxt_t = e_t if idx == len(chunks) - 1 else cur_t + dur_ch
            bursts.append({"start": round(cur_t, 2), "end": round(nxt_t, 2), "text": ch})
            cur_t = nxt_t
    return bursts


def build_ass_subtitles(
    clip_duration: float,
    hook_text: str,
    hook_color: str,
    hook_bg: bool,
    watermark: str,
    subtitles: List[Dict[str, Any]],
    sub_color: str,
    sub_size: int,
    sub_style: str,
    sub_margin_v: int = 330,
    hook_size: int = 56,
    watermark_size: int = 32,
) -> str:
    """Build an ASS script with viral pop-in 2-3 word highlighted subtitles, top hook, and watermark."""
    hook_primary = _hex_to_ass_bgr(hook_color or "#FFFFFF", "00")
    accent_bgr = _hex_to_ass_bgr(sub_color or "#FFE600", "00")
    white_bgr = "&H00FFFFFF"
    outline_black = "&H00000000"
    back_box = "&H99080A14" if hook_bg else "&H80000000"
    hook_border_style = 3 if hook_bg else 1
    sub_border_style = 3 if sub_style == "box" else 1
    sub_back = "&HBB080A14" if sub_style == "box" else "&H80000000"
    sub_outline_w = 0 if sub_style == "box" else 9
    hook_fs = max(32, min(96, int(hook_size or 58))) if int(hook_size or 0) > 0 else 0
    sub_fs = max(48, min(145, int(sub_size or 96)))
    wm_fs = max(18, min(56, int(watermark_size or 32))) if int(watermark_size or 0) > 0 else 0

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1920",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Hook,Liberation Sans,{max(32, hook_fs)},{hook_primary},{hook_primary},{outline_black},{back_box},-1,0,0,0,100,100,0,0,{hook_border_style},7,3,8,70,70,130,1",
        f"Style: Caption,Liberation Sans,{sub_fs},{white_bgr},{white_bgr},{outline_black},{sub_back},-1,0,0,0,100,100,0.5,0,{sub_border_style},{sub_outline_w},4,2,55,55,{sub_margin_v},1",
        f"Style: Watermark,Liberation Sans,{max(18, wm_fs)},&H60FFFFFF,&H60FFFFFF,&H88000000,&H00000000,-1,0,0,0,100,100,1,0,1,2,1,2,40,40,95,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    end_ts = _format_ass_time(clip_duration)

    if hook_fs > 0 and hook_text and hook_text.strip():
        lines.append(
            f"Dialogue: 2,0:00:00.00,{end_ts},Hook,,0,0,0,,{_escape_ass_text(hook_text.strip())}"
        )

    if wm_fs > 0 and watermark and watermark.strip():
        lines.append(
            f"Dialogue: 1,0:00:00.00,{end_ts},Watermark,,0,0,0,,{_escape_ass_text(watermark.strip())}"
        )

    bursts = _split_viral_bursts(subtitles)
    for sub in bursts:
        raw_txt = sub["text"].upper()
        s_t = max(0.0, float(sub["start"]))
        e_t = min(clip_duration, float(sub["end"]))
        if e_t <= s_t:
            continue
        words = raw_txt.split()
        pop_anim = r"{\an2\fscx115\fscy115\t(0,85,\fscx100\fscy100)}"
        if len(words) >= 2:
            lead = _escape_ass_text(" ".join(words[:-1]))
            punch = _escape_ass_text(words[-1])
            styled_txt = f"{pop_anim}{lead} {{\\c{accent_bgr}}}{punch}"
        else:
            styled_txt = f"{pop_anim}{{\\c{accent_bgr}}}{_escape_ass_text(raw_txt)}"
        lines.append(
            f"Dialogue: 3,{_format_ass_time(s_t)},{_format_ass_time(e_t)},Caption,,0,0,0,,{styled_txt}"
        )

    return "\n".join(lines) + "\n"


def _build_atempo_chain(speed: float) -> str:
    """Build chained atempo filters since FFmpeg atempo accepts 0.5..2.0."""
    parts = []
    remaining = speed
    while remaining > 2.0:
        parts.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        parts.append("atempo=0.5")
        remaining /= 0.5
    parts.append(f"atempo={remaining:.4f}")
    return ",".join(parts)


def _build_track_expr(
    track_points: List[Dict[str, Any]],
    key: str,
    fallback: float,
    speed: float = 1.0,
) -> str:
    """Build a piecewise-linear FFmpeg crop coordinate expression (0..1) over output time t."""
    pts: List[tuple[float, float]] = []
    for raw in track_points or []:
        try:
            t_val = max(0.0, float(raw.get("t", 0.0))) / max(0.5, speed)
            v_val = max(0.05, min(0.95, float(raw.get(key, fallback))))
            if not pts or t_val > pts[-1][0] + 0.05:
                pts.append((t_val, v_val))
        except Exception:
            continue
    if len(pts) < 2:
        return f"{fallback:.4f}"
    pts = pts[:8]
    expr = f"{pts[-1][1]:.4f}"
    for i in range(len(pts) - 2, -1, -1):
        t0, v0 = pts[i]
        t1, v1 = pts[i + 1]
        dt = max(0.10, t1 - t0)
        dv = v1 - v0
        if abs(dv) < 0.002:
            seg = f"{v0:.4f}"
        else:
            seg = f"({v0:.4f}+({dv:.4f})*clip((t-{t0:.2f})/{dt:.2f},0,1))"
        if i == len(pts) - 2:
            expr = seg
        else:
            expr = f"if(lt(t,{t1:.2f}),{seg},{expr})"
    return expr


def render_clip(
    source_path: Path,
    output_path: Path,
    settings: Dict[str, Any],
    music_path: Optional[Path] = None,
    secondary_path: Optional[Path] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> Path:
    """Render a vertical 9:16 edited clip with FFmpeg."""
    source_path = Path(source_path).resolve()
    output_path = Path(output_path).resolve()
    if music_path is not None:
        music_path = Path(music_path).resolve()
    if secondary_path is not None:
        secondary_path = Path(secondary_path).resolve()

    ffmpeg = get_ffmpeg_exe()
    info = probe_video(source_path)
    src_has_audio = bool(info.get("has_audio", True))

    start = max(0.0, float(settings.get("start", 0.0)))
    end = float(settings.get("end", info.get("duration") or 15.0))
    if end <= start:
        end = start + 5.0
    raw_duration = end - start

    speed = float(settings.get("speed", 1.0))
    speed = max(0.5, min(2.0, speed))
    out_duration = raw_duration / speed

    framing = settings.get("framing", "blur_center")
    pan_x = max(0.0, min(1.0, float(settings.get("pan_x", 0.5))))
    focus_x = max(0.15, min(0.85, float(settings.get("focus_x", pan_x))))
    focus_y = max(0.20, min(0.80, float(settings.get("focus_y", 0.5))))
    auto_zoom = bool(settings.get("auto_zoom", True))
    zoom_factor = max(1.0, min(1.50, float(settings.get("zoom_factor", 1.26 if auto_zoom else 1.0))))
    track_points = list(settings.get("focus_track") or [])
    fx_expr = _build_track_expr(track_points, "x", focus_x, speed=speed) if track_points else f"{focus_x:.4f}"
    fy_expr = _build_track_expr(track_points, "y", focus_y, speed=speed) if track_points else f"{focus_y:.4f}"
    brightness = max(-0.4, min(0.4, float(settings.get("brightness", 0.0))))
    contrast = max(0.5, min(1.8, float(settings.get("contrast", 1.0))))
    saturation = max(0.0, min(2.0, float(settings.get("saturation", 1.0))))
    fps = int(settings.get("fps", 30))
    orig_vol = max(0.0, min(2.0, float(settings.get("orig_volume", 1.0))))
    music_vol = max(0.0, min(1.5, float(settings.get("music_volume", 0.14))))

    output_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="gta6_render_") as tmpdir:
        tmp = Path(tmpdir)
        if framing == "streamer_cam" and str(settings.get("cam_pos", "top")) == "bottom":
            sub_margin_v = 720
        elif framing == "blur_fit":
            sub_margin_v = 480
        elif framing in ("blur_center", "split_cinema"):
            sub_margin_v = 335
        else:
            sub_margin_v = 310
        ass_content = build_ass_subtitles(
            clip_duration=out_duration,
            hook_text=str(settings.get("hook_text", "")),
            hook_color=str(settings.get("hook_color", "#FFFFFF")),
            hook_bg=bool(settings.get("hook_bg", True)),
            watermark=str(settings.get("watermark", "")),
            subtitles=list(settings.get("subtitles") or []),
            sub_color=str(settings.get("sub_color", "#FFE600")),
            sub_size=int(settings.get("sub_size", 96)),
            sub_style=str(settings.get("sub_style", "outline")),
            sub_margin_v=sub_margin_v,
            hook_size=int(settings.get("hook_size", 58)),
            watermark_size=int(settings.get("watermark_size", 32)),
        )
        (tmp / "overlay.ass").write_text(ass_content, encoding="utf-8")

        eq_filter = f"eq=brightness={brightness:.3f}:contrast={contrast:.3f}:saturation={saturation:.3f}"
        pts_filter = f"setpts=PTS/{speed:.4f}" if abs(speed - 1.0) > 0.01 else "null"

        has_secondary = (
            framing == "dual_split"
            and secondary_path is not None
            and secondary_path.exists()
        )
        if has_secondary:
            base_chain = (
                f"[0:v]{pts_filter},{eq_filter},"
                f"scale=1080:960:force_original_aspect_ratio=increase,crop=1080:960,setsar=1[vtop];"
                f"[1:v]scale=1080:960:force_original_aspect_ratio=increase,crop=1080:960,setsar=1[vbot];"
                f"[vtop][vbot]vstack=inputs=2"
            )
        elif framing == "streamer_cam":
            cx = max(0.0, min(0.9, float(settings.get("cam_x", 0.015))))
            cy = max(0.0, min(0.9, float(settings.get("cam_y", 0.66))))
            cw = max(0.1, min(1.0 - cx, float(settings.get("cam_w", 0.26))))
            ch = max(0.1, min(1.0 - cy, float(settings.get("cam_h", 0.32))))
            cam_pos = str(settings.get("cam_pos", "top"))
            cam_h_px = 700
            game_h_px = 1920 - cam_h_px
            stack_order = "[vgame][vcam]" if cam_pos == "bottom" else "[vcam][vgame]"
            # Clean single-scale 1080x1220 top gameplay with smooth horizontal tracking
            base_chain = (
                f"[0:v]{pts_filter},{eq_filter},unsharp=5:5:0.45:5:5:0.0,split=2[vs_cam][vs_game];"
                f"[vs_cam]crop='iw*{cw:.4f}':'ih*{ch:.4f}':'iw*{cx:.4f}':'ih*{cy:.4f}',"
                f"scale=1080:{cam_h_px}:force_original_aspect_ratio=increase,crop=1080:{cam_h_px},setsar=1[vcam];"
                f"[vs_game]scale=1080:{game_h_px}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1080:{game_h_px}:'max(0,min(iw-1080,(iw-1080)*({fx_expr})))':0,setsar=1[vgame];"
                f"{stack_order}vstack=inputs=2"
            )
        elif framing == "crop_fill":
            do_focus_zoom = bool(track_points or (auto_zoom and zoom_factor > 1.04))
            z_fill = max(1.08, zoom_factor) if do_focus_zoom else 1.0
            scale_fill_w = int(round(1080 * z_fill))
            scale_fill_h = int(round(1920 * z_fill))
            focus_zoom = (
                f",scale={scale_fill_w}:{scale_fill_h}:flags=lanczos,"
                f"crop=1080:1920:'max(0,min(iw-1080,(iw-1080)*({fx_expr})))':'max(0,min(ih-1920,(ih-1920)*({fy_expr})))'"
                if do_focus_zoom
                else ""
            )
            base_chain = (
                f"[0:v]{pts_filter},{eq_filter},unsharp=5:5:0.45:5:5:0.0,"
                f"scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1080:1920:'max(0,min(iw-1080,(iw-1080)*({fx_expr})))':0"
                f"{focus_zoom},"
                f"setsar=1"
            )
        elif framing == "blur_fit":
            # Full-width uncropped fit over dark ambient blur: preserves 100% of baked subtitles and wide action
            base_chain = (
                f"[0:v]{pts_filter},{eq_filter},unsharp=5:5:0.45:5:5:0.0,split=2[bg][fg];"
                f"[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                f"boxblur=16:2,scale=1080:1920:flags=bilinear,eq=brightness=-0.26[bgb];"
                f"[fg]scale=1080:1920:force_original_aspect_ratio=decrease:flags=lanczos,setsar=1[fgc];"
                f"[bgb][fgc]overlay=(W-w)/2:(H-h)/2,setsar=1"
            )
        elif framing == "split_cinema":
            fg_h = 940
            base_chain = (
                f"[0:v]{pts_filter},{eq_filter},unsharp=5:5:0.45:5:5:0.0,split=2[bg][fg];"
                f"[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                f"boxblur=10:2,scale=1080:1920:flags=bilinear,eq=brightness=-0.18:saturation=1.2[bgb];"
                f"[fg]scale=1080:{fg_h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1080:{fg_h}:'max(0,min(iw-1080,(iw-1080)*({fx_expr})))':0,setsar=1[fgc];"
                f"[bgb][fgc]overlay=(W-w)/2:490,setsar=1"
            )
        else:
            # blur_center: steady 1080x1220 vertical crop; zoom/pan only when real face motion or distant face warrants it
            fg_h = 1220
            do_blur_zoom = bool(track_points or (auto_zoom and zoom_factor > 1.04))
            z_eff = max(1.08, zoom_factor) if do_blur_zoom else 1.0
            scale_w = int(round(1080 * z_eff))
            scale_h = int(round(fg_h * z_eff))
            base_chain = (
                f"[0:v]{pts_filter},{eq_filter},unsharp=5:5:0.45:5:5:0.0,split=2[bg][fg];"
                f"[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                f"boxblur=10:2,scale=1080:1920:flags=bilinear,eq=brightness=-0.16[bgb];"
                f"[fg]scale={scale_w}:{scale_h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1080:{fg_h}:'max(0,min(iw-1080,(iw-1080)*({fx_expr})))':'max(0,min(ih-{fg_h},(ih-{fg_h})*({fy_expr})))',setsar=1[fgc];"
                f"[bgb][fgc]overlay=(W-w)/2:(H-h)/2,setsar=1"
            )

        video_filter = f"{base_chain},ass=overlay.ass,format=yuv420p[vout]"

        cmd: List[str] = [
            ffmpeg,
            "-y",
            "-ss",
            f"{start:.3f}",
            "-t",
            f"{raw_duration:.3f}",
            "-i",
            str(source_path),
        ]

        next_idx = 1
        if has_secondary:
            cmd.extend(["-stream_loop", "-1", "-t", f"{out_duration:.3f}", "-i", str(secondary_path)])
            next_idx += 1

        has_music = music_path is not None and music_path.exists() and music_vol > 0.001
        music_idx = next_idx if has_music else -1
        if has_music:
            cmd.extend(["-stream_loop", "-1", "-t", f"{out_duration:.3f}", "-i", str(music_path)])

        filter_parts = [video_filter]
        audio_map: List[str] = []

        atempo = _build_atempo_chain(speed) if abs(speed - 1.0) > 0.01 else "anull"
        fade_start = max(0.0, out_duration - 0.8)

        if src_has_audio and has_music:
            filter_parts.append(
                f"[0:a]{atempo},dynaudnorm=f=150:g=11,volume={orig_vol:.2f}[aorig];"
                f"[{music_idx}:a]volume={music_vol:.2f},afade=t=in:st=0:d=0.6,afade=t=out:st={fade_start:.2f}:d=0.8[amus];"
                f"[aorig][amus]amix=inputs=2:duration=first:dropout_transition=2[aout]"
            )
            audio_map = ["-map", "[aout]"]
        elif src_has_audio:
            filter_parts.append(f"[0:a]{atempo},dynaudnorm=f=150:g=11,volume={orig_vol:.2f}[aout]")
            audio_map = ["-map", "[aout]"]
        elif has_music:
            filter_parts.append(
                f"[{music_idx}:a]volume={music_vol:.2f},afade=t=out:st={fade_start:.2f}:d=0.8[aout]"
            )
            audio_map = ["-map", "[aout]"]

        cmd.extend(
            [
                "-filter_complex",
                ";".join(filter_parts),
                "-map",
                "[vout]",
                *audio_map,
                "-r",
                str(fps),
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "19",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                "-progress",
                "pipe:1",
                str(output_path),
            ]
        )

        err_log_path = tmp / "ffmpeg_err.log"
        with err_log_path.open("w", encoding="utf-8", errors="replace") as err_f:
            proc = subprocess.Popen(
                cmd,
                cwd=str(tmp),
                stdout=subprocess.PIPE,
                stderr=err_f,
                text=True,
                encoding="utf-8",
                errors="replace",
            )

            if proc.stdout:
                for line in proc.stdout:
                    line = line.strip()
                    if line.startswith("out_time_us=") and progress_cb:
                        try:
                            us = int(line.split("=", 1)[1])
                            sec = us / 1_000_000.0
                            pct = min(98.0, max(2.0, (sec / max(0.1, out_duration)) * 100.0))
                            progress_cb(pct, f"Renderizando clip... {pct:.0f}%")
                        except ValueError:
                            pass

            proc.wait()

        if proc.returncode != 0 or not output_path.exists():
            stderr_out = err_log_path.read_text(encoding="utf-8", errors="replace") if err_log_path.exists() else ""
            tail = "\n".join(stderr_out.splitlines()[-12:])
            raise RuntimeError(f"FFmpeg falló al renderizar:\n{tail}")

    if progress_cb:
        progress_cb(100.0, "Clip renderizado")
    return output_path
