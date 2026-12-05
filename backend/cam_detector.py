import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

FACE_CASCADE_PATH = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
FACE_ALT_CASCADE_PATH = Path(cv2.data.haarcascades) / "haarcascade_frontalface_alt2.xml"
FACE_PROFILE_CASCADE_PATH = Path(cv2.data.haarcascades) / "haarcascade_profileface.xml"
SMILE_CASCADE_PATH = Path(cv2.data.haarcascades) / "haarcascade_smile.xml"


def _classify_corner(cx: float, cy: float) -> str:
    horiz = "left" if cx < 0.5 else "right"
    vert = "top" if cy < 0.5 else "bottom"
    return f"{vert}_{horiz}"


def _is_edge_candidate(nx: float, ny: float, nw: float, nh: float) -> bool:
    """True only if face sits inside a corner or side PIP streamer webcam zone (never center IRL)."""
    cx = nx + nw / 2.0
    cy = ny + nh / 2.0
    in_side_pip = cx < 0.27 or cx > 0.73
    in_tb_strip = (cy < 0.24 or cy > 0.75) and (cx < 0.36 or cx > 0.64)
    # Real PIP streamer webcams span roughly 1.8%..14.5% of frame width
    reasonable_size = 0.018 <= nw <= 0.145
    return reasonable_size and (in_side_pip or in_tb_strip)


def _region_has_motion(
    sampled_grays: List[np.ndarray],
    nx: float,
    ny: float,
    nw: float,
    nh: float,
    min_mean_diff: float = 1.15,
    percentile: float = 0.72,
) -> bool:
    """Reject frozen photos/posters/avatars while allowing gamers who stay still between reactions."""
    if len(sampled_grays) < 3:
        return False
    diffs: List[float] = []
    prev_crop: Optional[np.ndarray] = None
    for gray in sampled_grays:
        gh, gw = gray.shape[:2]
        x1 = max(0, min(gw - 2, int(nx * gw)))
        y1 = max(0, min(gh - 2, int(ny * gh)))
        x2 = max(x1 + 2, min(gw, int((nx + nw) * gw)))
        y2 = max(y1 + 2, min(gh, int((ny + nh) * gh)))
        crop = cv2.resize(gray[y1:y2, x1:x2], (64, 64), interpolation=cv2.INTER_AREA).astype(np.float32)
        if prev_crop is not None:
            diffs.append(float(np.mean(np.abs(crop - prev_crop))))
        prev_crop = crop
    if not diffs:
        return False
    diffs_sorted = sorted(diffs)
    idx = max(0, min(len(diffs_sorted) - 1, int(len(diffs_sorted) * percentile)))
    active_intervals = sum(1 for d in diffs_sorted if d >= 1.2)
    return diffs_sorted[idx] >= min_mean_diff or (active_intervals >= 2 and diffs_sorted[-1] >= 2.0)


def _dedup_faces(faces: List[Tuple[int, int, int, int]]) -> List[Tuple[int, int, int, int]]:
    """Merge overlapping cascade detections from default + alt cascades in the same frame."""
    merged: List[Tuple[int, int, int, int]] = []
    for (fx, fy, fw, fh) in sorted(faces, key=lambda f: f[2] * f[3], reverse=True):
        cx, cy = fx + fw / 2.0, fy + fh / 2.0
        if any(abs(cx - (mx + mw / 2.0)) < max(fw, mw) * 0.5 and abs(cy - (my + mh / 2.0)) < max(fh, mh) * 0.5 for (mx, my, mw, mh) in merged):
            continue
        merged.append((fx, fy, fw, fh))
    return merged


def _has_pip_corner_anchor(
    sampled_grays: List[np.ndarray],
    cam_x: float,
    cam_y: float,
    cam_w: float,
    cam_h: float,
) -> bool:
    """True if corner ROI sits anchored cleanly on an outer frame edge or shows a rectangular PIP border seam."""
    touches_lr = cam_x <= 0.065 or (cam_x + cam_w) >= 0.935
    touches_tb = cam_y <= 0.065 or (cam_y + cam_h) >= 0.935
    if touches_lr or touches_tb:
        return True
    if not sampled_grays:
        return False
    # Check inner horizontal/vertical edges of candidate box for straight webcam frame seams across samples
    border_hits = 0
    for gray in sampled_grays[:5]:
        gh, gw = gray.shape[:2]
        x1 = max(2, min(gw - 4, int(cam_x * gw)))
        y1 = max(2, min(gh - 4, int(cam_y * gh)))
        x2 = max(x1 + 4, min(gw - 3, int((cam_x + cam_w) * gw)))
        y2 = max(y1 + 4, min(gh - 3, int((cam_y + cam_h) * gh)))
        edge_strength = 0.0
        if cam_y > 0.06:
            edge_strength = max(edge_strength, float(np.mean(np.abs(gray[y1, x1:x2].astype(np.float32) - gray[y1 - 2, x1:x2].astype(np.float32)))))
        if cam_y + cam_h < 0.94:
            edge_strength = max(edge_strength, float(np.mean(np.abs(gray[y2, x1:x2].astype(np.float32) - gray[y2 + 2, x1:x2].astype(np.float32)))))
        if cam_x > 0.06:
            edge_strength = max(edge_strength, float(np.mean(np.abs(gray[y1:y2, x1].astype(np.float32) - gray[y1:y2, x1 - 2].astype(np.float32)))))
        if cam_x + cam_w < 0.94:
            edge_strength = max(edge_strength, float(np.mean(np.abs(gray[y1:y2, x2].astype(np.float32) - gray[y1:y2, x2 + 2].astype(np.float32)))))
        if edge_strength >= 14.0:
            border_hits += 1
    return border_hits >= 3


def detect_streamer_webcam(video_path: Path) -> Dict[str, Any]:
    """Detect fixed corner PIP streamer webcam vs IRL/multi-person full-frame video."""
    default_box: Dict[str, Any] = {
        "found": False,
        "fullscreen_cam": False,
        "is_irl": False,
        "confidence": 0.0,
        "corner": "bottom_left",
        "cam_x": 0.015,
        "cam_y": 0.66,
        "cam_w": 0.26,
        "cam_h": 0.32,
    }

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return default_box

    try:
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1280)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 720)
        if total_frames <= 0 or width <= 0 or height <= 0:
            return default_box
        if height > width:
            default_box["is_irl"] = True
            return default_box

        face_cascade = cv2.CascadeClassifier(str(FACE_CASCADE_PATH))
        alt_cascade = cv2.CascadeClassifier(str(FACE_ALT_CASCADE_PATH))
        profile_cascade = cv2.CascadeClassifier(str(FACE_PROFILE_CASCADE_PATH))
        if face_cascade.empty():
            return default_box

        sample_fracs = [0.06, 0.14, 0.24, 0.34, 0.45, 0.56, 0.66, 0.76, 0.86, 0.94]
        detections: List[Tuple[float, float, float, float]] = []
        fullscreen_faces: List[Tuple[float, float, float]] = []
        sampled_grays: List[np.ndarray] = []
        center_multi_frames = 0
        center_face_frames = 0

        for frac in sample_fracs:
            frame_idx = max(0, min(total_frames - 1, int(total_frames * frac)))
            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            sampled_grays.append(gray)
            min_side = max(22, int(min(width, height) * 0.028))
            faces = list(
                face_cascade.detectMultiScale(
                    gray,
                    scaleFactor=1.08,
                    minNeighbors=5,
                    minSize=(min_side, min_side),
                )
            )
            if not alt_cascade.empty():
                faces.extend(
                    list(
                        alt_cascade.detectMultiScale(
                            gray,
                            scaleFactor=1.08,
                            minNeighbors=5,
                            minSize=(min_side, min_side),
                        )
                    )
                )
            faces = _dedup_faces(faces)

            center_faces_in_frame = 0
            for (fx, fy, fw, fh) in faces:
                nx, ny, nw, nh = fx / width, fy / height, fw / width, fh / height
                fcx = nx + nw / 2.0
                fcy = ny + nh / 2.0
                if 0.24 <= fcx <= 0.76 and 0.16 <= fcy <= 0.84 and nw >= 0.045:
                    center_faces_in_frame += 1
                if nw >= 0.065 and 0.20 <= fcx <= 0.80:
                    fullscreen_faces.append((fcx, fcy, nw))
                elif _is_edge_candidate(nx, ny, nw, nh):
                    detections.append((nx, ny, nw, nh))
            if center_faces_in_frame >= 1:
                center_face_frames += 1
            if center_faces_in_frame >= 2:
                center_multi_frames += 1

        best_cluster: List[Tuple[float, float, float, float]] = []
        for det in detections:
            dcx = det[0] + det[2] / 2.0
            dcy = det[1] + det[3] / 2.0
            cluster = [
                other
                for other in detections
                if abs((other[0] + other[2] / 2.0) - dcx) < 0.060
                and abs((other[1] + other[3] / 2.0) - dcy) < 0.060
            ]
            if len(cluster) > len(best_cluster):
                best_cluster = cluster

        # Boost-scan corner strips ONLY when not clearly a fullscreen/center IRL scene
        if len(best_cluster) < 4 and sampled_grays and len(fullscreen_faces) < 2 and center_face_frames < 2:
            extra_dets: List[Tuple[float, float, float, float]] = []
            edge_zones = [
                (0.0, 0.0, 0.30, 0.42),
                (0.70, 0.0, 1.0, 0.42),
                (0.0, 0.54, 0.30, 1.0),
                (0.70, 0.54, 1.0, 1.0),
                (0.0, 0.26, 0.27, 0.74),
                (0.73, 0.26, 1.0, 0.74),
            ]
            for g in sampled_grays:
                gh, gw = g.shape[:2]
                for (rx1, ry1, rx2, ry2) in edge_zones:
                    x1, y1 = int(rx1 * gw), int(ry1 * gh)
                    x2, y2 = int(rx2 * gw), int(ry2 * gh)
                    roi = cv2.resize(g[y1:y2, x1:x2], None, fx=1.6, fy=1.6, interpolation=cv2.INTER_LINEAR)
                    c_faces = list(face_cascade.detectMultiScale(roi, scaleFactor=1.08, minNeighbors=5, minSize=(32, 32)))
                    if not alt_cascade.empty():
                        c_faces.extend(list(alt_cascade.detectMultiScale(roi, scaleFactor=1.08, minNeighbors=5, minSize=(32, 32))))
                    if not profile_cascade.empty():
                        c_faces.extend(list(profile_cascade.detectMultiScale(roi, scaleFactor=1.08, minNeighbors=5, minSize=(32, 32))))
                        roi_flip = cv2.flip(roi, 1)
                        r_w = roi.shape[1]
                        for (pfx, pfy, pfw, pfh) in profile_cascade.detectMultiScale(roi_flip, scaleFactor=1.08, minNeighbors=5, minSize=(32, 32)):
                            c_faces.append((max(0, r_w - pfx - pfw), pfy, pfw, pfh))
                    for (fx, fy, fw, fh) in _dedup_faces(c_faces):
                        nx = (x1 + fx / 1.6) / gw
                        ny = (y1 + fy / 1.6) / gh
                        nw = (fw / 1.6) / gw
                        nh = (fh / 1.6) / gh
                        if _is_edge_candidate(nx, ny, nw, nh):
                            extra_dets.append((nx, ny, nw, nh))
            for det in extra_dets:
                dcx = det[0] + det[2] / 2.0
                dcy = det[1] + det[3] / 2.0
                cluster = [
                    other
                    for other in extra_dets
                    if abs((other[0] + other[2] / 2.0) - dcx) < 0.055
                    and abs((other[1] + other[3] / 2.0) - dcy) < 0.055
                ]
                if len(cluster) > len(best_cluster):
                    best_cluster = cluster

        # Strict check: require >=4 tightly-locked detections AND outer corner/PIP seam anchor
        min_needed = 6 if center_face_frames >= 2 else 4
        if len(best_cluster) >= min_needed and len(fullscreen_faces) < 3:
            cxs = [d[0] + d[2] / 2.0 for d in best_cluster]
            cys = [d[1] + d[3] / 2.0 for d in best_cluster]
            nws = [d[2] for d in best_cluster]
            if float(np.std(cxs)) <= 0.026 and float(np.std(cys)) <= 0.026 and float(np.std(nws)) <= 0.025:
                avg_x = float(np.mean([d[0] for d in best_cluster]))
                avg_y = float(np.mean([d[1] for d in best_cluster]))
                avg_w = float(np.mean(nws))
                avg_h = float(np.mean([d[3] for d in best_cluster]))
                if _region_has_motion(sampled_grays, avg_x, avg_y, avg_w, avg_h):
                    cx = avg_x + avg_w / 2.0
                    cy = avg_y + avg_h / 2.0
                    cam_w = float(np.clip(avg_w * 3.1, 0.18, 0.36))
                    cam_h = float(np.clip(max(avg_h * 3.2, cam_w * 0.78), 0.24, 0.44))
                    cam_x = cx - cam_w / 2.0
                    cam_y = cy - cam_h * 0.42
                    if cam_x < 0.06:
                        cam_x = 0.0
                    elif cam_x + cam_w > 0.94:
                        cam_x = 1.0 - cam_w
                    if cam_y < 0.06:
                        cam_y = 0.0
                    elif cam_y + cam_h > 0.94:
                        cam_y = 1.0 - cam_h
                    cam_x = float(np.clip(cam_x, 0.0, max(0.0, 1.0 - cam_w)))
                    cam_y = float(np.clip(cam_y, 0.0, max(0.0, 1.0 - cam_h)))
                    if _has_pip_corner_anchor(sampled_grays, cam_x, cam_y, cam_w, cam_h):
                        confidence = min(1.0, len(best_cluster) / max(1.0, len(sample_fracs)))
                        return {
                            "found": True,
                            "fullscreen_cam": False,
                            "is_irl": False,
                            "confidence": round(confidence, 2),
                            "corner": _classify_corner(cx, cy),
                            "cam_x": round(cam_x, 3),
                            "cam_y": round(cam_y, 3),
                            "cam_w": round(cam_w, 3),
                            "cam_h": round(cam_h, 3),
                        }

        # No fixed corner webcam found -> classify as IRL/podcast if center/multi faces dominate
        is_irl_scene = center_multi_frames >= 2 or len(fullscreen_faces) >= 2 or center_face_frames >= 3
        if is_irl_scene:
            default_box["is_irl"] = True
            if len(fullscreen_faces) >= 2:
                mean_fx = float(np.mean([f[0] for f in fullscreen_faces]))
                mean_fy = float(np.mean([f[1] for f in fullscreen_faces]))
                if _region_has_motion(sampled_grays, max(0.0, mean_fx - 0.18), max(0.0, mean_fy - 0.18), 0.36, 0.36, min_mean_diff=1.6):
                    default_box["fullscreen_cam"] = True
                    default_box["face_x"] = round(mean_fx, 3)
                    default_box["face_y"] = round(mean_fy, 3)
                    default_box["confidence"] = round(min(1.0, len(fullscreen_faces) / len(sample_fracs)), 2)
            return default_box

        return default_box
    finally:
        cap.release()


def _extract_face_descriptor(face_gray: np.ndarray) -> np.ndarray:
    """Compute illumination-normalized 48x48 grayscale + coarse structural descriptor."""
    resized = cv2.resize(face_gray, (48, 48), interpolation=cv2.INTER_AREA)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(6, 6))
    eq = clahe.apply(resized).astype(np.float32)
    eq = (eq - eq.mean()) / (eq.std() + 1e-5)

    coarse = cv2.resize(eq, (16, 16), interpolation=cv2.INTER_AREA)
    vec = np.concatenate([eq.flatten() * 0.75, coarse.flatten() * 0.65])
    norm = np.linalg.norm(vec)
    return vec / (norm + 1e-6)


def _crop_largest_face(bgr_img: np.ndarray) -> Optional[np.ndarray]:
    """Detect and return the largest face grayscale crop in an image."""
    face_cascade = cv2.CascadeClassifier(str(FACE_CASCADE_PATH))
    if face_cascade.empty() or bgr_img is None or bgr_img.size == 0:
        return None
    gray = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2GRAY)
    faces = face_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(28, 28))
    if len(faces) == 0:
        return None
    x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
    return gray[y : y + h, x : x + w]


def save_streamer_face_image(faces_dir: Path, streamer_name: str, img_bytes: bytes) -> Path:
    """Save a cropped face (or full photo fallback) into the streamer face bank."""
    faces_dir.mkdir(parents=True, exist_ok=True)
    clean_name = re.sub(r"[^A-Za-z0-9ÁÉÍÓÚáéíóúÑñ_-]+", "_", streamer_name.strip()).strip("_") or "Streamer"
    arr = np.frombuffer(img_bytes, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None:
        raise ValueError("Imagen inválida")
    crop = _crop_largest_face(bgr)
    out_img = cv2.resize(crop, (160, 160)) if crop is not None else cv2.resize(bgr, (160, 160))
    dest = faces_dir / f"{clean_name}.jpg"
    cv2.imwrite(str(dest), out_img)
    return dest


def capture_streamer_face_from_video(
    video_path: Path,
    timestamp_sec: float,
    faces_dir: Path,
    streamer_name: str,
    cam_box: Optional[Dict[str, Any]] = None,
) -> Path:
    """Capture the streamer's face at a given timestamp in the video and save to face bank."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError("No se pudo abrir el video")
    try:
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, timestamp_sec) * 1000.0)
        ok, frame = cap.read()
        if not ok or frame is None:
            raise RuntimeError("No se pudo leer el frame")
        h, w = frame.shape[:2]
        if cam_box and cam_box.get("found"):
            x1 = int(cam_box["cam_x"] * w)
            y1 = int(cam_box["cam_y"] * h)
            x2 = min(w, x1 + int(cam_box["cam_w"] * w))
            y2 = min(h, y1 + int(cam_box["cam_h"] * h))
            roi = frame[y1:y2, x1:x2]
        else:
            roi = frame
        crop = _crop_largest_face(roi)
        if crop is None:
            crop = _crop_largest_face(frame)
        if crop is None:
            raise RuntimeError("No se detectó ningún rostro en ese momento del video")
        faces_dir.mkdir(parents=True, exist_ok=True)
        clean_name = re.sub(r"[^A-Za-z0-9ÁÉÍÓÚáéíóúÑñ_-]+", "_", streamer_name.strip()).strip("_") or "Streamer"
        dest = faces_dir / f"{clean_name}.jpg"
        cv2.imwrite(str(dest), cv2.resize(crop, (160, 160)))
        return dest
    finally:
        cap.release()


def identify_streamer_face(
    video_path: Path,
    faces_dir: Path,
    cam_box: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Compare faces in the video webcam against saved streamer reference photos."""
    if not faces_dir.exists():
        return None
    bank: List[Tuple[str, np.ndarray]] = []
    for img_path in faces_dir.glob("*.jpg"):
        img = cv2.imread(str(img_path), cv2.IMREAD_GRAYSCALE)
        if img is None:
            continue
        bank.append((img_path.stem.replace("_", " "), _extract_face_descriptor(img)))

    if not bank:
        return None

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return None

    try:
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1280)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 720)
        if total_frames <= 0:
            return None

        best_name = ""
        best_sim = 0.0
        for frac in (0.15, 0.35, 0.55, 0.75):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(total_frames * frac))
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            if cam_box and cam_box.get("found"):
                x1 = int(cam_box["cam_x"] * w)
                y1 = int(cam_box["cam_y"] * h)
                x2 = min(w, x1 + int(cam_box["cam_w"] * w))
                y2 = min(h, y1 + int(cam_box["cam_h"] * h))
                roi = frame[y1:y2, x1:x2]
            else:
                roi = frame
            crop = _crop_largest_face(roi)
            if crop is None:
                continue
            desc = _extract_face_descriptor(crop)
            for name, ref_desc in bank:
                sim = float(np.dot(desc, ref_desc))
                if sim > best_sim:
                    best_sim = sim
                    best_name = name

        if best_name and best_sim >= 0.52:
            return {"name": best_name, "confidence": round(best_sim, 2)}
        return None
    finally:
        cap.release()


def score_face_moments(
    video_path: Path,
    windows: List[Tuple[float, float]],
    cam_box: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Score candidate time windows by face presence, smiles/expressions, and facial motion."""
    if not windows:
        return []

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return [{"face_ratio": 0.0, "smile_ratio": 0.0, "motion_score": 0.0, "face_score": 0.0} for _ in windows]

    face_cascade = cv2.CascadeClassifier(str(FACE_CASCADE_PATH))
    smile_cascade = cv2.CascadeClassifier(str(SMILE_CASCADE_PATH))
    has_cam = bool(cam_box and cam_box.get("found"))
    results: List[Dict[str, Any]] = []

    try:
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1280)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 720)

        for start, end in windows:
            span = max(1.0, end - start)
            sample_times = [start + span * f for f in (0.15, 0.35, 0.55, 0.75, 0.9)]
            face_hits = 0
            smile_hits = 0
            motion_vals: List[float] = []
            detail_vals: List[float] = []
            prev_roi: Optional[np.ndarray] = None

            for ts in sample_times:
                cap.set(cv2.CAP_PROP_POS_MSEC, ts * 1000.0)
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue

                full_small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (160, 90))
                edges = cv2.Canny(full_small, 50, 140)
                detail_vals.append(float(np.mean(edges > 0)))

                if has_cam and cam_box:
                    x1 = max(0, int(cam_box["cam_x"] * w))
                    y1 = max(0, int(cam_box["cam_y"] * h))
                    x2 = min(w, x1 + int(cam_box["cam_w"] * w))
                    y2 = min(h, y1 + int(cam_box["cam_h"] * h))
                    roi_bgr = frame[y1:y2, x1:x2]
                else:
                    roi_bgr = frame

                if roi_bgr.size == 0:
                    continue

                gray = cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2GRAY)
                small_roi = cv2.resize(gray, (96, 96))
                if prev_roi is not None:
                    diff = float(np.mean(np.abs(small_roi.astype(np.float32) - prev_roi.astype(np.float32))))
                    motion_vals.append(diff)
                prev_roi = small_roi

                if not face_cascade.empty():
                    faces = face_cascade.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=3, minSize=(24, 24))
                    if len(faces) > 0:
                        face_hits += 1
                        if not smile_cascade.empty():
                            fx, fy, fw, fh = max(faces, key=lambda f: f[2] * f[3])
                            face_roi = gray[fy : fy + fh, fx : fx + fw]
                            smiles = smile_cascade.detectMultiScale(face_roi, scaleFactor=1.5, minNeighbors=12)
                            if len(smiles) > 0:
                                smile_hits += 1

            n = max(1, len(sample_times))
            face_ratio = face_hits / n
            smile_ratio = smile_hits / n
            avg_motion = float(np.mean(motion_vals)) if motion_vals else 0.0
            motion_norm = min(1.0, avg_motion / 18.0)
            avg_detail = float(np.mean(detail_vals)) if detail_vals else 0.0

            # High score when face is present + smiling/reacting + animated in webcam
            face_score = (face_ratio * 10.0) + (smile_ratio * 6.0) + (motion_norm * 5.0)
            results.append({
                "face_ratio": round(face_ratio, 2),
                "smile_ratio": round(smile_ratio, 2),
                "motion_score": round(motion_norm, 2),
                "detail_score": round(avg_detail, 4),
                "face_score": round(face_score, 2),
            })
        return results
    finally:
        cap.release()


def detect_gameplay_focus(
    video_path: Path,
    start: float,
    end: float,
    cam_box: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Find focal center, subject/face timeline track, and zoom factor for dynamic 9:16 panning."""
    default_focus = {
        "focus_x": 0.5,
        "focus_y": 0.5,
        "needs_zoom": False,
        "zoom_factor": 1.0,
        "heavy_edit": False,
        "is_already_vertical": False,
        "centered_talking_head": False,
        "recommended_framing": "blur_center",
        "track_points": [],
    }
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return default_focus

    try:
        orig_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1280)
        orig_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 720)
        is_already_vertical = orig_h > orig_w

        span = max(1.0, end - start)
        fracs = (0.06, 0.19, 0.32, 0.45, 0.58, 0.71, 0.84, 0.94)
        sample_times = [start + span * f for f in fracs]
        gw, gh = 160, 90
        heat = np.zeros((gh, gw), dtype=np.float32)
        prev_gray: Optional[np.ndarray] = None
        cuts = 0

        cascade_main = cv2.CascadeClassifier(str(FACE_ALT_CASCADE_PATH if FACE_ALT_CASCADE_PATH.exists() else FACE_CASCADE_PATH))
        cascade_prof = cv2.CascadeClassifier(str(FACE_PROFILE_CASCADE_PATH)) if FACE_PROFILE_CASCADE_PATH.exists() else None

        raw_points: List[Tuple[float, float, float, float]] = []
        face_points: List[Tuple[float, float, float]] = []
        face_heights: List[float] = []

        for idx_t, ts in enumerate(sample_times):
            cap.set(cv2.CAP_PROP_POS_MSEC, ts * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            full_gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            small = cv2.resize(full_gray, (gw, gh)).astype(np.float32)
            edges = cv2.Sobel(small, cv2.CV_32F, 1, 1, ksize=3)
            energy = np.abs(edges) * 0.25
            if prev_gray is not None:
                frame_diff = float(np.mean(np.abs(small - prev_gray)))
                if frame_diff > 30.0:
                    cuts += 1
                energy += np.abs(small - prev_gray) * 1.4
            prev_gray = small

            # Mask out PIP webcam region when cropping webcam separately
            if cam_box and cam_box.get("found"):
                x1 = max(0, int(cam_box["cam_x"] * gw))
                y1 = max(0, int(cam_box["cam_y"] * gh))
                x2 = min(gw, x1 + int(cam_box["cam_w"] * gw))
                y2 = min(gh, y1 + int(cam_box["cam_h"] * gh))
                energy[y1:y2, x1:x2] = 0.0

            # Ignore top/bottom 8% HUD/title margins
            energy[: int(gh * 0.08), :] = 0.0
            energy[int(gh * 0.92) :, :] = 0.0
            heat += energy

            # Detect faces on a fast 480px-wide frame for active speaker/subject tracking
            det_w = 480
            det_h = max(120, int(round(orig_h * (det_w / max(1, orig_w)))))
            det_gray = cv2.resize(full_gray, (det_w, det_h))
            best_face: Optional[Tuple[float, float, float, float]] = None

            if not cascade_main.empty():
                faces = cascade_main.detectMultiScale(
                    det_gray, scaleFactor=1.14, minNeighbors=4, minSize=(22, 22)
                )
                if len(faces) == 0 and cascade_prof is not None and not cascade_prof.empty():
                    faces = cascade_prof.detectMultiScale(
                        det_gray, scaleFactor=1.16, minNeighbors=4, minSize=(22, 22)
                    )
                if len(faces) > 0:
                    best_score = -1.0
                    for (fx_px, fy_px, fw_px, fh_px) in faces:
                        cx = (fx_px + fw_px * 0.5) / det_w
                        cy = (fy_px + fh_px * 0.5) / det_h
                        if cam_box and cam_box.get("found"):
                            if (
                                cam_box["cam_x"] <= cx <= cam_box["cam_x"] + cam_box["cam_w"]
                                and cam_box["cam_y"] <= cy <= cam_box["cam_y"] + cam_box["cam_h"]
                            ):
                                continue
                        # Weight large foreground faces + active motion around that face
                        gx1 = max(0, int((fx_px / det_w) * gw))
                        gy1 = max(0, int((fy_px / det_h) * gh))
                        gx2 = min(gw, max(gx1 + 1, int(((fx_px + fw_px) / det_w) * gw)))
                        gy2 = min(gh, max(gy1 + 1, int(((fy_px + fh_px) / det_h) * gh)))
                        local_act = float(np.mean(energy[gy1:gy2, gx1:gx2])) if gy2 > gy1 and gx2 > gx1 else 0.0
                        area_norm = (fw_px * fh_px) / float(det_w * det_h)
                        center_bias = 1.15 - 0.35 * abs(cx - 0.5)
                        f_score = area_norm * center_bias * (1.0 + min(2.0, local_act / 18.0))
                        if f_score > best_score:
                            best_score = f_score
                            best_face = (cx, min(0.68, cy + 0.04), fh_px / float(det_h), f_score)

            t_rel = round(max(0.0, ts - start), 2)
            if best_face is not None:
                face_heights.append(best_face[2])
                face_points.append((t_rel, best_face[0], best_face[1]))
                raw_points.append((t_rel, best_face[0], best_face[1], 1.0))
            elif float(energy.max()) > 1e-3:
                eb = cv2.GaussianBlur(energy, (15, 15), 0)
                _, _, _, mloc = cv2.minMaxLoc(eb)
                raw_points.append((t_rel, mloc[0] / max(1, gw - 1), mloc[1] / max(1, gh - 1), 0.35))

        heavy_edit = bool(is_already_vertical or cuts >= 6)
        if is_already_vertical:
            return {
                **default_focus,
                "heavy_edit": heavy_edit,
                "is_already_vertical": True,
                "recommended_framing": "crop_fill",
            }
        if float(heat.max()) <= 1e-3:
            return {**default_focus, "heavy_edit": heavy_edit}

        heat_blur = cv2.GaussianBlur(heat, (15, 15), 0)
        _, _, _, max_loc = cv2.minMaxLoc(heat_blur)
        base_fx = float(np.clip(max_loc[0] / max(1, gw - 1), 0.22, 0.78))
        base_fy = float(np.clip(max_loc[1] / max(1, gh - 1), 0.24, 0.72))
        if abs(base_fx - 0.5) < 0.10:
            base_fx = 0.5

        # Pan only when a real face traverses significantly horizontally;
        # static talking heads / fixed webcams / normal gameplay stay rock-steady without dizzy wobble
        track_points: List[Dict[str, float]] = []
        face_span_x = (
            max(p[1] for p in face_points) - min(p[1] for p in face_points)
            if len(face_points) >= 4
            else 0.0
        )
        if len(face_points) >= 4:
            fxs = [float(np.clip(p[1], 0.16, 0.84)) for p in face_points]
            fys = [float(np.clip(p[2], 0.22, 0.70)) for p in face_points]
            base_fx = round(float(np.median(fxs)), 3)
            base_fy = round(float(np.median(fys)), 3)
            if abs(base_fx - 0.5) < 0.08:
                base_fx = 0.5
            if face_span_x >= 0.16:
                for i, p in enumerate(face_points):
                    x_prev = fxs[i - 1] if i > 0 else fxs[i]
                    x_next = fxs[i + 1] if i + 1 < len(fxs) else fxs[i]
                    y_prev = fys[i - 1] if i > 0 else fys[i]
                    y_next = fys[i + 1] if i + 1 < len(fys) else fys[i]
                    track_points.append({
                        "t": p[0],
                        "x": round(0.25 * x_prev + 0.50 * fxs[i] + 0.25 * x_next, 3),
                        "y": round(0.25 * y_prev + 0.50 * fys[i] + 0.25 * y_next, 3),
                    })

        med_fh = float(np.median(face_heights)) if face_heights else 0.0
        centered_talking_head = bool(
            not is_already_vertical
            and not heavy_edit
            and len(face_points) >= 4
            and med_fh >= 0.16
            and face_span_x < 0.22
            and abs(base_fx - 0.5) < 0.18
        )
        if centered_talking_head:
            zoom_factor = 1.0
        elif med_fh > 0.0 and med_fh < 0.14:
            zoom_factor = 1.24
        elif med_fh > 0.0 and med_fh < 0.21:
            zoom_factor = 1.14
        elif track_points:
            zoom_factor = 1.12
        else:
            zoom_factor = 1.0

        needs_zoom = bool(track_points or zoom_factor > 1.04)
        return {
            "focus_x": round(base_fx, 3),
            "focus_y": round(base_fy, 3),
            "needs_zoom": needs_zoom,
            "zoom_factor": round(zoom_factor, 2),
            "heavy_edit": heavy_edit,
            "is_already_vertical": is_already_vertical,
            "centered_talking_head": centered_talking_head,
            "recommended_framing": ("crop_fill" if centered_talking_head else "blur_center"),
            "track_points": track_points,
        }
    finally:
        cap.release()


def _has_letter_strokes(gray_crop: np.ndarray) -> bool:
    """True if horizontal intensity profile inside bbox oscillates like real letters (not water/lamps)."""
    if gray_crop.size == 0 or gray_crop.shape[1] < 6 or gray_crop.shape[0] < 6:
        return False
    mid = gray_crop[max(0, gray_crop.shape[0] // 4) : min(gray_crop.shape[0], (3 * gray_crop.shape[0]) // 4), :]
    if mid.size == 0:
        return False
    profile = np.mean(mid.astype(np.float32), axis=0)
    rng = float(np.max(profile) - np.min(profile))
    if rng < 45.0:
        return False
    thresh = (float(np.max(profile)) + float(np.min(profile))) * 0.5
    above = profile >= thresh
    transitions = int(np.sum(above[1:] != above[:-1]))
    # Single char has >= 2 edge transitions; multi-char word has many
    min_tr = 6 if gray_crop.shape[1] >= 48 else 2
    return transitions >= min_tr


def _detect_text_blobs_in_band(bgr_band: np.ndarray) -> Tuple[int, np.ndarray]:
    """Detect real character or bold connected-word subtitle lines with stroke & baseline validation."""
    if bgr_band is None or bgr_band.size == 0:
        return 0, np.zeros((1, 1), dtype=np.uint8)
    bh_orig, bw_orig = bgr_band.shape[:2]
    target_w = 640
    target_h = max(48, int(round(bh_orig * (target_w / max(1, bw_orig)))))
    norm = cv2.resize(bgr_band, (target_w, target_h), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(norm, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(norm, cv2.COLOR_BGR2GRAY)

    # Variant A: white letters (even inside purple/red/dark pills) or vivid yellow/cyan/green/pink text
    bright_text = ((hsv[:, :, 2] >= 200) & (hsv[:, :, 1] <= 70)) | ((hsv[:, :, 2] >= 180) & (hsv[:, :, 1] >= 95))
    dark_min = cv2.erode(gray, np.ones((7, 7), np.uint8))
    contrasty = (gray.astype(np.int16) - dark_min.astype(np.int16)) >= 52

    # Variant B: dark text inside bright/white caption pill boxes
    light_max = cv2.dilate(gray, np.ones((7, 7), np.uint8))
    dark_in_box = (gray <= 58) & ((light_max.astype(np.int16) - gray.astype(np.int16)) >= 95)

    mask = ((bright_text & contrasty) | dark_in_box).astype(np.uint8) * 255
    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)

    char_boxes: List[Tuple[int, int, int, int]] = []
    word_boxes: List[Tuple[int, int, int, int]] = []
    for idx in range(1, num_labels):
        x, y, bw, bh, area = stats[idx]
        if not (9 <= bh <= 52 and 20 <= area <= 5500):
            continue
        roi = gray[y : y + bh, x : x + bw]
        if 2 <= bw <= 42 and area <= 1100 and 0.12 <= (bw / max(1.0, bh)) <= 2.4:
            if (area / max(1.0, bw * bh)) >= 0.18 and _has_letter_strokes(roi):
                char_boxes.append((x, y, bw, bh))
        elif 28 <= bw <= 240 and (bw / max(1.0, bh)) >= 1.2:
            if (area / max(1.0, bw * bh)) >= 0.22 and _has_letter_strokes(roi):
                word_boxes.append((x, y, bw, bh))

    best_score = 0
    valid_mask = np.zeros_like(mask)
    # Score 1: aligned individual letter glyphs (>= 5 on same horizontal baseline, centered span)
    for (x1, y1, w1, h1) in char_boxes:
        yb1 = y1 + h1
        peers = [
            (x2, y2, w2, h2)
            for (x2, y2, w2, h2) in char_boxes
            if abs((y2 + h2) - yb1) <= 7 and max(h1, h2) <= min(h1, h2) * 2.1
        ]
        if len(peers) >= 5:
            peers.sort(key=lambda b: b[0])
            xs = [b[0] for b in peers]
            span_l, span_r = xs[0], peers[-1][0] + peers[-1][2]
            max_gap = max((xs[k + 1] - (peers[k][0] + peers[k][2])) for k in range(len(xs) - 1))
            if max_gap <= 60 and (span_r - span_l) >= 55 and span_l <= target_w * 0.68 and span_r >= target_w * 0.32:
                best_score = max(best_score, len(peers))
                for (px, py, pw, ph) in peers:
                    valid_mask[py : py + ph, px : px + pw] = 255

    # Score 2: aligned connected word blobs (>= 2 words on same baseline or 1 wide centered phrase)
    for (x1, y1, w1, h1) in word_boxes:
        yb1 = y1 + h1
        wpeers = [
            (x2, y2, w2, h2)
            for (x2, y2, w2, h2) in word_boxes
            if abs((y2 + h2) - yb1) <= 8 and max(h1, h2) <= min(h1, h2) * 1.8
        ]
        total_span = sum(b[2] for b in wpeers)
        if len(wpeers) >= 2 and total_span >= 80:
            span_l = min(b[0] for b in wpeers)
            span_r = max(b[0] + b[2] for b in wpeers)
            if span_l <= target_w * 0.65 and span_r >= target_w * 0.35:
                best_score = max(best_score, 6 + len(wpeers))
                for (px, py, pw, ph) in wpeers:
                    valid_mask[py : py + ph, px : px + pw] = 255
        elif w1 >= 110 and x1 <= target_w * 0.60 and (x1 + w1) >= target_w * 0.40:
            # Verify rich horizontal stroke transitions across wide merged caption phrase
            mid_row = gray[y1 + h1 // 3 : y1 + (2 * h1) // 3, x1 : x1 + w1]
            if mid_row.size > 0:
                prof = np.mean(mid_row.astype(np.float32), axis=0)
                th = (float(np.max(prof)) + float(np.min(prof))) * 0.5
                ab = prof >= th
                if int(np.sum(ab[1:] != ab[:-1])) >= 12:
                    best_score = max(best_score, 6)
                    valid_mask[y1 : y1 + h1, x1 : x1 + w1] = 255

    return best_score, valid_mask


def detect_baked_subtitles(video_path: Path, start: float, end: float) -> Dict[str, Any]:
    """Detect whether a video segment already has hardcoded/baked-in subtitles across any common position."""
    out = {"has_baked_subs": False, "has_top_text": False, "reason": ""}
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return out

    try:
        span = max(1.0, float(end) - float(start))
        sample_times = [
            float(start) + span * f
            for f in (0.06, 0.15, 0.24, 0.33, 0.42, 0.51, 0.60, 0.69, 0.78, 0.87, 0.94)
        ]
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1280)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 720)

        # Scan common caption zones: lower/bottom captions (0.72..0.985), center captions (0.48..0.72), top hooks (0.04..0.24)
        bands = {
            "lower": (0.10, 0.68, 0.90, 0.99),
            "middle": (0.16, 0.44, 0.84, 0.72),
            "top": (0.12, 0.03, 0.88, 0.24),
        }
        hits: Dict[str, List[np.ndarray]] = {"lower": [], "middle": [], "top": []}

        for ts in sample_times:
            cap.set(cv2.CAP_PROP_POS_MSEC, ts * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            for bname, (rx1, ry1, rx2, ry2) in bands.items():
                crop = frame[int(ry1 * h) : int(ry2 * h), int(rx1 * w) : int(rx2 * w)]
                cnt, mask = _detect_text_blobs_in_band(crop)
                if cnt >= 4:
                    hits[bname].append(mask)

        def _is_dynamic_text(masks: List[np.ndarray]) -> bool:
            if len(masks) < 2:
                return False
            changed_pairs = 0
            for i in range(len(masks) - 1):
                a = masks[i] > 0
                b = masks[i + 1] > 0
                union = float(np.sum(a | b))
                if union > 40.0:
                    iou = float(np.sum(a & b)) / union
                    if iou < 0.72:
                        changed_pairs += 1
            return changed_pairs >= 2

        lower_dynamic = _is_dynamic_text(hits["lower"]) or len(hits["lower"]) >= 4
        mid_dynamic = _is_dynamic_text(hits["middle"]) or len(hits["middle"]) >= 4
        top_static_or_dyn = len(hits["top"]) >= 3

        if lower_dynamic or mid_dynamic:
            out["has_baked_subs"] = True
            out["reason"] = "lower" if lower_dynamic else "middle"
        if top_static_or_dyn:
            out["has_top_text"] = True
        return out
    finally:
        cap.release()
