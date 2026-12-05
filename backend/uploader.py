import json
import mimetypes
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def inspect_cookies_txt(raw_text: str) -> Dict[str, Any]:
    """Validate Netscape cookies.txt structure and auth presence without exposing values."""
    cleaned = raw_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    stripped = cleaned.lstrip()
    if not stripped:
        return {"valid_format": False, "reason": "El archivo cookies.txt está vacío.", "normalized": "", "yt_count": 0, "has_auth_cookies": False, "warning": ""}
    if stripped.startswith(("[", "{")):
        return {"valid_format": False, "reason": "Subiste JSON en lugar de formato Netscape (.txt). En la extensión elige Export (Netscape), no JSON.", "normalized": "", "yt_count": 0, "has_auth_cookies": False, "warning": ""}
    if stripped.lower().startswith(("<!doctype", "<html")):
        return {"valid_format": False, "reason": "El archivo parece una página HTML, no un cookies.txt válido.", "normalized": "", "yt_count": 0, "has_auth_cookies": False, "warning": ""}

    yt_count = 0
    names = set()
    for line in cleaned.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain = parts[0].strip().lower()
        name = parts[5].strip()
        if "youtube.com" in domain or "google.com" in domain:
            yt_count += 1
            if name:
                names.add(name)

    if yt_count == 0:
        return {
            "valid_format": False,
            "reason": "No se encontraron cookies de youtube.com en formato Netscape válido. Abre youtube.com y usa 'Get cookies.txt LOCALLY' -> Export.",
            "normalized": "",
            "yt_count": 0,
            "has_auth_cookies": False,
            "warning": "",
        }

    has_login = "LOGIN_INFO" in names and bool(names & {"SID", "SAPISID", "__Secure-1PSID", "__Secure-3PSID"})
    warning = ""
    if not has_login:
        warning = "Faltan cookies de sesión (LOGIN_INFO/SID). Asegúrate de estar logueado en youtube.com y exportar en ventana Incógnito."

    return {
        "valid_format": True,
        "reason": "",
        "normalized": cleaned,
        "yt_count": yt_count,
        "has_auth_cookies": has_login,
        "warning": warning,
    }


def get_youtube_status(creds_dir: Path) -> Dict[str, Any]:
    """Check whether YouTube OAuth client_secrets.json, token.json, and cookies.txt exist."""
    client_secrets = creds_dir / "client_secrets.json"
    token_file = creds_dir / "youtube_token.json"
    cookies_file = creds_dir / "cookies.txt"
    has_google_libs = False
    try:
        import googleapiclient.discovery  # noqa: F401
        import google_auth_oauthlib.flow  # noqa: F401
        has_google_libs = True
    except ImportError:
        has_google_libs = False

    has_cookies = cookies_file.exists() and cookies_file.stat().st_size > 10
    cookies_has_auth = False
    cookies_warning = ""
    if has_cookies:
        try:
            info = inspect_cookies_txt(cookies_file.read_text(encoding="utf-8", errors="replace"))
            cookies_has_auth = bool(info.get("has_auth_cookies"))
            cookies_warning = str(info.get("warning") or "")
        except OSError:
            pass

    return {
        "has_libs": has_google_libs,
        "has_client_secrets": client_secrets.exists(),
        "is_authorized": token_file.exists(),
        "has_cookies": has_cookies,
        "cookies_has_auth": cookies_has_auth,
        "cookies_warning": cookies_warning,
        "client_secrets_path": str(client_secrets),
    }


def save_manual_oauth_client(creds_dir: Path, client_id: str, client_secret: str) -> Path:
    """Create a Desktop App client_secrets.json from pasted Client ID and Client Secret."""
    payload = {
        "installed": {
            "client_id": client_id.strip(),
            "client_secret": client_secret.strip(),
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }
    dest = creds_dir / "client_secrets.json"
    dest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return dest


def authorize_youtube_local(creds_dir: Path) -> Dict[str, Any]:
    """Run local OAuth browser flow once and store youtube_token.json."""
    client_secrets = creds_dir / "client_secrets.json"
    token_file = creds_dir / "youtube_token.json"
    if not client_secrets.exists():
        raise FileNotFoundError(
            f"Falta el archivo {client_secrets}. Descárgalo desde Google Cloud Console (OAuth Desktop App)."
        )

    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), YOUTUBE_SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True)
    token_file.write_text(creds.to_json(), encoding="utf-8")
    return {"authorized": True, "token_path": str(token_file)}


def upload_to_youtube_shorts(
    creds_dir: Path,
    video_path: Path,
    title: str,
    description: str,
    tags: Optional[list] = None,
    privacy_status: str = "private",
    thumbnail_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Upload a vertical MP4 clip to YouTube Shorts via YouTube Data API v3."""
    token_file = creds_dir / "youtube_token.json"
    if not token_file.exists():
        raise RuntimeError("YouTube no está autorizado todavía. Conecta tu cuenta en Piloto Automático.")

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    creds = Credentials.from_authorized_user_file(str(token_file), YOUTUBE_SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token_file.write_text(creds.to_json(), encoding="utf-8")

    youtube = build("youtube", "v3", credentials=creds)

    clean_title = title.strip()[:95]
    if "#Shorts" not in clean_title and len(clean_title) <= 86:
        clean_title = f"{clean_title} #Shorts"

    body = {
        "snippet": {
            "title": clean_title,
            "description": description[:4900],
            "tags": tags or ["GTA6", "GTAVI", "Shorts", "ViceCity", "RockstarGames"],
            "categoryId": "20",  # Gaming
        },
        "status": {
            "privacyStatus": privacy_status if privacy_status in {"public", "private", "unlisted"} else "private",
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(str(video_path), chunksize=4 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        _, response = request.next_chunk()

    vid_id = response.get("id", "")
    if vid_id and thumbnail_path is not None and thumbnail_path.exists():
        try:
            youtube.thumbnails().set(
                videoId=vid_id,
                media_body=MediaFileUpload(str(thumbnail_path), mimetype="image/jpeg"),
            ).execute()
        except Exception:
            pass
    return {
        "platform": "youtube",
        "video_id": vid_id,
        "url": f"https://youtube.com/shorts/{vid_id}" if vid_id else "",
        "privacy": body["status"]["privacyStatus"],
    }


def post_to_webhook(
    webhook_url: str,
    video_path: Path,
    metadata: Dict[str, Any],
) -> Dict[str, Any]:
    """Send rendered clip + metadata via multipart/form-data to n8n / Make / Zapier / custom webhook."""
    from backend.media_engine import validate_public_http_url

    webhook_url = validate_public_http_url(webhook_url)
    boundary = f"----GTA6Clipper{uuid.uuid4().hex}"
    parts = []

    def _add_field(name: str, value: str) -> None:
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )

    _add_field("title", str(metadata.get("title", "")))
    _add_field("description", str(metadata.get("description", "")))
    _add_field("hashtags", str(metadata.get("hashtags", "")))
    _add_field("category", str(metadata.get("category", "")))
    _add_field("source_url", str(metadata.get("source_url", "")))
    _add_field("metadata_json", json.dumps(metadata, ensure_ascii=False))

    mime = mimetypes.guess_type(str(video_path))[0] or "video/mp4"
    file_header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="video"; filename="{video_path.name}"\r\n'
        f"Content-Type: {mime}\r\n\r\n"
    ).encode("utf-8")
    parts.append(file_header)
    parts.append(video_path.read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    body = b"".join(parts)
    req = urllib.request.Request(
        webhook_url,
        data=body,
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        resp_text = resp.read().decode("utf-8", errors="replace")
        return {"status": resp.status, "response": resp_text[:400]}
