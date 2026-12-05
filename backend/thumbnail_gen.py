import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

from backend.cam_detector import FACE_CASCADE_PATH

_REMBG_SESSION = None


def _get_rembg_session():
    global _REMBG_SESSION
    if _REMBG_SESSION is None:
        from rembg import new_session
        try:
            _REMBG_SESSION = new_session("u2net_human_seg")
        except Exception:
            _REMBG_SESSION = new_session("u2net")
    return _REMBG_SESSION


def _cutout_person_ai(rgba_or_rgb: Image.Image) -> Image.Image:
    """Use rembg AI segmentation to cleanly remove the streamer's room background."""
    from rembg import remove

    session = _get_rembg_session()
    cutout = remove(rgba_or_rgb.convert("RGB"), session=session).convert("RGBA")

    # Clean stray near-transparent noise
    arr = np.array(cutout)
    alpha = arr[:, :, 3]
    alpha = np.where(alpha < 35, 0, alpha)
    arr[:, :, 3] = alpha
    clean = Image.fromarray(arr, mode="RGBA")

    bbox = clean.getbbox()
    if bbox:
        clean = clean.crop(bbox)
    return clean


def _load_font(size: int) -> ImageFont.FreeTypeFont:
    for candidate in (
        r"C:\Windows\Fonts\impact.ttf",
        r"C:\Windows\Fonts\ariblk.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\calibrib.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    ):
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size=size)
            except Exception:
                pass
    return ImageFont.load_default(size=size)


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> List[str]:
    words = text.split()
    lines: List[str] = []
    cur: List[str] = []
    for w in words:
        trial = " ".join([*cur, w])
        bbox = draw.textbbox((0, 0), trial, font=font)
        if bbox[2] - bbox[0] <= max_width or not cur:
            cur.append(w)
        else:
            lines.append(" ".join(cur))
            cur = [w]
    if cur:
        lines.append(" ".join(cur))
    return lines[:3]


def _extract_frames_for_thumbnail(
    video_path: Path,
    source_path: Optional[Path] = None,
    timestamp_sec: Optional[float] = None,
    cam_box: Optional[Dict[str, Any]] = None,
    faces_dir: Optional[Path] = None,
    streamer_name: str = "",
) -> Tuple[Optional[Image.Image], Image.Image, int, int]:
    """Extract crisp gameplay and full streamer webcam (head+shoulders) plus target (W, H)."""
    target_w, target_h = 1080, 1920
    cap_out = cv2.VideoCapture(str(video_path))
    if cap_out.isOpened():
        tw = int(cap_out.get(cv2.CAP_PROP_FRAME_WIDTH) or 1080)
        th = int(cap_out.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1920)
        if tw > 0 and th > 0:
            target_w, target_h = tw, th
        cap_out.release()

    use_src = source_path is not None and source_path.exists()
    read_path = source_path if use_src else video_path

    cap = cv2.VideoCapture(str(read_path))
    face_cascade = cv2.CascadeClassifier(str(FACE_CASCADE_PATH))

    best_cam_bgr: Optional[np.ndarray] = None
    best_game_bgr: Optional[np.ndarray] = None

    if cap.isOpened():
        try:
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1080)
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1920)
            is_vertical = h > w

            if use_src and timestamp_sec is not None:
                base_frame = int(max(0.0, timestamp_sec) * fps)
                probe_indices = [
                    max(0, min(total - 1, base_frame + int(fps * off)))
                    for off in (0.0, 2.5, -2.0, 5.0, 8.0)
                ]
            else:
                probe_indices = [
                    max(0, min(max(0, total - 1), int(total * frac)))
                    for frac in (0.45, 0.25, 0.65, 0.12, 0.80)
                ]

            for idx in probe_indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue

                if is_vertical:
                    # Exported 9:16 clip: webcam may sit at bottom (63.5%..100%) or top (16%..36.5%)
                    bot_cam = frame[int(h * 0.635) :, :]
                    top_cam = frame[int(h * 0.16) : int(h * 0.365), :]
                    cam_region = bot_cam
                    game_region = frame[int(h * 0.08) : int(h * 0.63), :]
                else:
                    # Crisp 16:9 source video: only extract AI sticker cutout when a real corner PIP webcam exists
                    game_region = frame
                    if cam_box and cam_box.get("found"):
                        x1 = max(0, int(cam_box["cam_x"] * w))
                        y1 = max(0, int(cam_box["cam_y"] * h))
                        x2 = min(w, x1 + int(cam_box["cam_w"] * w))
                        y2 = min(h, y1 + int(cam_box["cam_h"] * h))
                        cam_region = frame[y1:y2, x1:x2]
                        if best_cam_bgr is None and cam_region.size > 0:
                            best_cam_bgr = cam_region.copy()
                    else:
                        cam_region = np.empty((0, 0, 3), dtype=np.uint8)

                if best_game_bgr is None and game_region.size > 0:
                    best_game_bgr = game_region.copy()

                if is_vertical and (cam_box and cam_box.get("found")) and cam_region.size > 0 and not face_cascade.empty():
                    gray = cv2.cvtColor(cam_region, cv2.COLOR_BGR2GRAY)
                    faces = face_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=3, minSize=(28, 28))
                    if len(faces) == 0 and is_vertical:
                        # Also probe top webcam region if bottom had no face
                        g_top = cv2.cvtColor(top_cam, cv2.COLOR_BGR2GRAY)
                        t_faces = face_cascade.detectMultiScale(g_top, scaleFactor=1.1, minNeighbors=3, minSize=(28, 28))
                        if len(t_faces) > 0:
                            cam_region = top_cam
                            faces = t_faces
                            game_region = frame[int(h * 0.38) : int(h * 0.80), :]
                    if len(faces) > 0:
                        if is_vertical:
                            # Use full webcam crop (head + shoulders) around horizontal face center
                            fx, fy, fw, fh = max(faces, key=lambda f: f[2] * f[3])
                            rh, rw = cam_region.shape[:2]
                            cx1 = max(0, fx - int(fw * 0.9))
                            cx2 = min(rw, fx + fw + int(fw * 0.9))
                            best_cam_bgr = cam_region[:, cx1:cx2].copy()
                        else:
                            best_cam_bgr = cam_region.copy()
                        if game_region.size > 0:
                            best_game_bgr = game_region.copy()
                        break
        finally:
            cap.release()

    if best_game_bgr is None:
        bg_img = Image.new("RGB", (target_w, target_h), (16, 18, 36))
    else:
        bg_img = Image.fromarray(cv2.cvtColor(best_game_bgr, cv2.COLOR_BGR2RGB))

    cam_img: Optional[Image.Image] = None
    if best_cam_bgr is not None and best_cam_bgr.size > 0:
        cam_img = Image.fromarray(cv2.cvtColor(best_cam_bgr, cv2.COLOR_BGR2RGB))
    elif faces_dir and streamer_name:
        clean = re.sub(r"[^A-Za-z0-9ÁÉÍÓÚáéíóúÑñ_-]+", "_", streamer_name.strip()).strip("_")
        ref_path = faces_dir / f"{clean}.jpg"
        if ref_path.exists():
            cam_img = Image.open(ref_path).convert("RGB")

    return cam_img, bg_img, target_w, target_h


def _add_sticker_cutout(
    canvas: Image.Image,
    cutout_rgba: Image.Image,
    target_h: int,
    anchor_x: int,
    bottom_y: int,
) -> Image.Image:
    """Scale AI-cutout person and place with white sticker border + neon Miami backlight."""
    cw, ch = cutout_rgba.size
    scale = target_h / max(1, ch)
    nw, nh = max(1, int(cw * scale)), max(1, int(ch * scale))
    person = cutout_rgba.resize((nw, nh), Image.Resampling.LANCZOS)
    person = ImageEnhance.Contrast(person).enhance(1.12)
    person = ImageEnhance.Color(person).enhance(1.15)
    person = ImageEnhance.Sharpness(person).enhance(1.30)

    px = anchor_x - nw // 2
    py = bottom_y - nh

    # Pad into canvas-sized RGBA layer to build clean dilated sticker stroke & glow
    pad_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    pad_layer.paste(person, (px, py), person)
    alpha = pad_layer.getchannel("A")

    # Outer neon Miami pink/cyan aura behind the person
    aura_mask = alpha.filter(ImageFilter.MaxFilter(29)).filter(ImageFilter.GaussianBlur(24))
    aura = Image.new("RGBA", canvas.size, (255, 46, 147, 255))
    aura.putalpha(aura_mask)
    canvas = Image.alpha_composite(canvas, aura)

    # Crisp white sticker outline around the person cutout
    stroke_mask = alpha.filter(ImageFilter.MaxFilter(15))
    stroke = Image.new("RGBA", canvas.size, (255, 255, 255, 255))
    stroke.putalpha(stroke_mask)
    canvas = Image.alpha_composite(canvas, stroke)

    # Paste sharp cutout on top
    canvas = Image.alpha_composite(canvas, pad_layer)
    return canvas


def _draw_3d_text(
    draw: ImageDraw.ImageDraw,
    pos: Tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: Tuple[int, int, int, int],
) -> None:
    x, y = pos
    # Hard 3D drop shadow
    draw.text((x + 8, y + 10), text, font=font, fill=(0, 0, 0, 235), stroke_width=11, stroke_fill=(0, 0, 0, 235))
    # Main outlined headline
    draw.text((x, y), text, font=font, fill=fill, stroke_width=10, stroke_fill=(8, 9, 18, 255))


def generate_viral_thumbnail(
    video_path: Path,
    output_path: Path,
    headline: str = "MOMENTO VIRAL",
    streamer_name: str = "",
    cam_box: Optional[Dict[str, Any]] = None,
    faces_dir: Optional[Path] = None,
    source_path: Optional[Path] = None,
    timestamp_sec: Optional[float] = None,
    is_gta6: bool = False,
) -> Path:
    """Compose a pro AI-cutout viral thumbnail matching the video's exact resolution."""
    cam_img, game_img, W, H = _extract_frames_for_thumbnail(
        video_path,
        source_path=source_path,
        timestamp_sec=timestamp_sec,
        cam_box=cam_box,
        faces_dir=faces_dir,
        streamer_name=streamer_name,
    )

    # 1. Cover-resize crisp gameplay to (W, H) with vibrant Vice City grade
    gw, gh = game_img.size
    scale = max(W / max(1, gw), H / max(1, gh))
    nw, nh = int(gw * scale), int(gh * scale)
    game_res = game_img.resize((nw, nh), Image.Resampling.LANCZOS)
    left = (nw - W) // 2
    top = (nh - H) // 2
    canvas = game_res.crop((left, top, left + W, top + H)).convert("RGBA")
    canvas = canvas.filter(ImageFilter.GaussianBlur(1.4))
    canvas = ImageEnhance.Color(canvas).enhance(1.38)
    canvas = ImageEnhance.Contrast(canvas).enhance(1.16)

    # 2. Dramatic top & bottom dark gradient for depth
    grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    for y in range(int(H * 0.45)):
        alpha = int((1.0 - y / (H * 0.45)) * 225)
        gdraw.line([(0, y), (W, y)], fill=(8, 9, 22, alpha))
    for y in range(int(H * 0.68), H):
        alpha = int(((y - H * 0.68) / (H * 0.32)) * 185)
        gdraw.line([(0, y), (W, y)], fill=(8, 9, 22, alpha))
    canvas = Image.alpha_composite(canvas, grad)

    # 3. AI Cutout of the streamer (background removed!) placed prominently in lower half
    if cam_img is not None:
        try:
            cutout = _cutout_person_ai(cam_img)
        except Exception:
            cutout = cam_img.convert("RGBA")

        if H > W:
            target_person_h = int(H * 0.48)
            canvas = _add_sticker_cutout(canvas, cutout, target_person_h, int(W * 0.54), H)
        else:
            target_person_h = int(H * 0.84)
            canvas = _add_sticker_cutout(canvas, cutout, target_person_h, int(W * 0.76), H)

    draw = ImageDraw.Draw(canvas)

    badge_label = "GTA VI" if is_gta6 else "CLIP 9:16"
    if H > W:
        # 4. Vertical 9:16 pro badges + massive 3D typography at the top
        badge_font = _load_font(40)
        bb = draw.textbbox((0, 0), badge_label, font=badge_font)
        bw = bb[2] - bb[0]
        badge_x2 = 64 + bw + 56
        draw.rounded_rectangle([64, 78, badge_x2, 148], radius=16, fill=(255, 46, 147, 255))
        draw.text((92, 90), badge_label, font=badge_font, fill=(255, 255, 255, 255))

        if streamer_name.strip():
            tag_txt = streamer_name.strip().upper()[:18]
            tb = draw.textbbox((0, 0), tag_txt, font=badge_font)
            tw = tb[2] - tb[0]
            tx1 = badge_x2 + 22
            draw.rounded_rectangle(
                [tx1, 78, tx1 + tw + 52, 148],
                radius=16,
                fill=(10, 14, 28, 235),
                outline=(0, 229, 255, 255),
                width=4,
            )
            draw.text((tx1 + 26, 90), tag_txt, font=badge_font, fill=(0, 229, 255, 255))

        h_font = _load_font(112)
        lines = _wrap_text(draw, (headline or "VEGETTA PRUEBA GTA 6").upper(), h_font, W - 110)
        if len(lines) > 2:
            h_font = _load_font(94)
            lines = _wrap_text(draw, (headline or "VEGETTA PRUEBA GTA 6").upper(), h_font, W - 110)

        y_cur = 215 if len(lines) <= 2 else 195
        for idx, line in enumerate(lines):
            fill_col = (255, 230, 0, 255) if idx == len(lines) - 1 else (255, 255, 255, 255)
            lb = draw.textbbox((0, 0), line, font=h_font)
            lw = lb[2] - lb[0]
            _draw_3d_text(draw, ((W - lw) // 2, y_cur), line, h_font, fill_col)
            y_cur += 126 if len(lines) <= 2 else 108
    else:
        # Landscape 16:9 layout
        badge_font = _load_font(34)
        bb = draw.textbbox((0, 0), badge_label, font=badge_font)
        bw = bb[2] - bb[0]
        draw.rounded_rectangle([46, 44, 46 + bw + 44, 102], radius=14, fill=(255, 46, 147, 255))
        draw.text((68, 53), badge_label, font=badge_font, fill=(255, 255, 255, 255))

        h_font = _load_font(88)
        lines = _wrap_text(draw, (headline or "VEGETTA PRUEBA GTA 6").upper(), h_font, int(W * 0.56))
        y_cur = 190
        for idx, line in enumerate(lines):
            fill_col = (255, 230, 0, 255) if idx == len(lines) - 1 else (255, 255, 255, 255)
            _draw_3d_text(draw, (48, y_cur), line, h_font, fill_col)
            y_cur += 102

    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(str(output_path), format="JPEG", quality=94)
    return output_path
