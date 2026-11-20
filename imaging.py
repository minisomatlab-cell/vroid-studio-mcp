"""Pure-Pillow visual helpers for AI agents (zero OpenCV / zero numpy):
- Contact sheets (preset thumbnails)
- Multi-view & pose comparison storyboards
- On-demand ffmpeg video frame extraction
- Two-pupil 2D similarity alignment, semi-transparent overlay & animated APNG toggle
- Landmark & lower-face width measurement annotation
- Hair strand / accessory highlight & colored XYZ axis arrows
"""

from __future__ import annotations

import base64
import io
import json
import math
from pathlib import Path
import shutil
import subprocess

from PIL import Image, ImageDraw, ImageFont, ImageOps


def _font(size: int) -> ImageFont.ImageFont:
    for path in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\meiryo.ttc",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def to_png_bytes(im: Image.Image, max_side: int | None = 1280) -> tuple[bytes, tuple[int, int]]:
    out = im
    if max_side and max(im.width, im.height) > max_side:
        out = im.copy()
        out.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue(), out.size


def to_b64_png(im: Image.Image, max_side: int | None = 1280) -> tuple[str, tuple[int, int]]:
    raw, size = to_png_bytes(im, max_side=max_side)
    return base64.b64encode(raw).decode("ascii"), size


def decode_b64_png(b64: str) -> Image.Image:
    with Image.open(io.BytesIO(base64.b64decode(b64))) as im:
        return im.convert("RGB")


# ---------- Reference Image / Video Frame Extraction ----------


def load_reference_frame(path: Path, *, time_s: float | None = None, frame_number: int | None = None) -> tuple[Image.Image, dict]:
    ext = path.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
        with Image.open(path) as src:
            im = ImageOps.exif_transpose(src).convert("RGB")
        return im, {"source": "image", "path": str(path), "size": list(im.size)}

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("System `ffmpeg` is required to extract a frame from video files")

    cmd = [ffmpeg, "-v", "error"]
    meta = {"source": "video", "path": str(path)}
    if time_s is not None:
        cmd.extend(["-ss", f"{max(0.0, float(time_s)):.4f}", "-i", str(path), "-frames:v", "1"])
        meta["time_s"] = float(time_s)
    else:
        idx = max(0, int(frame_number or 0))
        cmd.extend(["-i", str(path), "-vf", f"select=eq(n\\,{idx})", "-vframes", "1"])
        meta["frame_number"] = idx
    cmd.extend(["-f", "image2pipe", "-vcodec", "png", "pipe:1"])

    proc = subprocess.run(cmd, capture_output=True, timeout=60)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(f"ffmpeg failed extracting frame from {path}: {proc.stderr.decode('utf-8', 'replace')[:300]}")
    with Image.open(io.BytesIO(proc.stdout)) as src:
        im = src.convert("RGB")
    meta["size"] = list(im.size)
    return im, meta


# ---------- Two-Pupil 2D Similarity Alignment & Comparison Pack ----------


def align_by_pupils(
    ref_img: Image.Image,
    ref_pupils: list[list[float]],
    base_size: tuple[int, int],
    base_pupils: list[list[float]],
) -> tuple[Image.Image, dict]:
    """Align ref_img onto base_size so ref_pupils [left, right] map onto base_pupils [left, right]."""
    (rx0, ry0), (rx1, ry1) = ref_pupils[0], ref_pupils[1]
    (bx0, by0), (bx1, by1) = base_pupils[0], base_pupils[1]

    rdx, rdy = rx1 - rx0, ry1 - ry0
    bdx, bdy = bx1 - bx0, by1 - by0
    rlen = math.hypot(rdx, rdy)
    blen = math.hypot(bdx, bdy)
    if rlen < 1e-3 or blen < 1e-3:
        raise ValueError("Pupil points are too close to compute alignment")

    # PIL Image.transform(AFFINE) takes inverse map: (dst_x, dst_y) -> (src_x, src_y)
    # Forward scale = blen / rlen, so inverse scale = rlen / blen.
    s = rlen / blen
    ang_r = math.atan2(rdy, rdx)
    ang_b = math.atan2(bdy, bdx)
    theta = ang_r - ang_b
    cos_t = s * math.cos(theta)
    sin_t = s * math.sin(theta)

    # Map base midpoint -> ref midpoint
    bmx, bmy = (bx0 + bx1) * 0.5, (by0 + by1) * 0.5
    rmx, rmy = (rx0 + rx1) * 0.5, (ry0 + ry1) * 0.5
    tx = rmx - (cos_t * bmx - sin_t * bmy)
    ty = rmy - (sin_t * bmx + cos_t * bmy)

    aligned = ref_img.convert("RGB").transform(
        base_size,
        Image.Transform.AFFINE,
        (cos_t, -sin_t, tx, sin_t, cos_t, ty),
        resample=Image.Resampling.BICUBIC,
        fillcolor=(28, 30, 36),
    )
    return aligned, {
        "scale": round(blen / rlen, 5),
        "rotation_deg": round(math.degrees(ang_b - ang_r), 3),
        "base_pupil_dist_px": round(blen, 2),
        "ref_pupil_dist_px": round(rlen, 2),
    }


def make_compare_pack(
    left_img: Image.Image,
    right_img: Image.Image,
    *,
    left_label: str = "Baseline / Ref",
    right_label: str = "Current",
    alpha: float = 0.5,
    crop: list[int] | None = None,
    toggle_path: Path | None = None,
) -> tuple[Image.Image, dict]:
    """Produce a 3-panel visual comparison strip (Left | Semi-Transparent Overlay | Right) + optional toggle APNG."""
    a = left_img.convert("RGB")
    b = right_img.convert("RGB")
    if a.size != b.size:
        b = b.resize(a.size, Image.Resampling.LANCZOS)
    if crop and len(crop) == 4:
        x0, y0, x1, y1 = [int(v) for v in crop]
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(a.width, x1), min(a.height, y1)
        if x1 > x0 and y1 > y0:
            a = a.crop((x0, y0, x1, y1))
            b = b.crop((x0, y0, x1, y1))

    overlay = Image.blend(a, b, max(0.0, min(1.0, float(alpha))))
    meta = {"size": list(a.size), "alpha": alpha}

    if toggle_path is not None:
        toggle_path.parent.mkdir(parents=True, exist_ok=True)
        # Stamp subtle labels on toggle frames so viewer immediately sees which frame is active
        fa, fb = a.copy(), b.copy()
        fnt = _font(20)
        for im, lbl in ((fa, left_label), (fb, right_label)):
            d = ImageDraw.Draw(im)
            bb = d.textbbox((0, 0), lbl, font=fnt)
            d.rectangle([8, 8, 22 + bb[2] - bb[0], 18 + bb[3] - bb[1]], fill="#111827")
            d.text((15, 11), lbl, fill="#ffffff", font=fnt)
        fa.save(toggle_path, "PNG", save_all=True, append_images=[fb], duration=650, loop=0)
        meta["toggle_apng"] = str(toggle_path)

    # 3-panel horizontal collage: [Left | Overlay | Right]
    panel_h = min(560, a.height)
    scale = panel_h / max(1, a.height)
    panel_w = max(1, round(a.width * scale))
    panels = [
        (left_label, a.resize((panel_w, panel_h), Image.Resampling.LANCZOS)),
        (f"Overlay ({int(round(alpha * 100))}%)", overlay.resize((panel_w, panel_h), Image.Resampling.LANCZOS)),
        (right_label, b.resize((panel_w, panel_h), Image.Resampling.LANCZOS)),
    ]
    pad = 6
    canvas = Image.new("RGB", (3 * panel_w + 4 * pad, panel_h + 2 * pad), "#18191e")
    draw = ImageDraw.Draw(canvas)
    fnt = _font(16)
    for i, (lbl, im) in enumerate(panels):
        x0 = pad + i * (panel_w + pad)
        canvas.paste(im, (x0, pad))
        bb = draw.textbbox((0, 0), lbl, font=fnt)
        draw.rectangle([x0 + 6, pad + 6, x0 + 18 + bb[2] - bb[0], pad + 14 + bb[3] - bb[1]], fill="#111827")
        draw.text((x0 + 12, pad + 9), lbl, fill="#f9fafb", font=fnt)

    return canvas, meta


# ---------- Contact Sheet & Multi-View / Pose Storyboards ----------


def make_contact_sheet(
    tiles: list[dict],
    *,
    tile_w: int = 240,
    tile_h: int = 240,
    cols: int | None = None,
) -> Image.Image:
    n = len(tiles)
    if n == 0:
        return Image.new("RGB", (tile_w, 80), "#1e1f24")
    cols = cols or (min(4, n) if n <= 16 else 4)
    rows = math.ceil(n / cols)
    pad = 8
    label_h = 34
    cell_w = tile_w + pad * 2
    cell_h = tile_h + label_h + pad * 2
    canvas = Image.new("RGB", (cols * cell_w, rows * cell_h), "#1a1b20")
    draw = ImageDraw.Draw(canvas)
    badge_font = _font(18)
    label_font = _font(14)

    for i, t in enumerate(tiles):
        r, c = divmod(i, cols)
        x0 = c * cell_w + pad
        y0 = r * cell_h + pad
        selected = bool(t.get("selected"))
        border_col = "#38bdf8" if selected else "#333642"
        draw.rectangle(
            [x0 - 2, y0 - 2, x0 + tile_w + 1, y0 + tile_h + label_h + 1],
            fill="#252730",
            outline=border_col,
            width=2 if selected else 1,
        )

        im = t.get("image")
        if im is not None:
            thumb = im.convert("RGBA")
            thumb.thumbnail((tile_w, tile_h), Image.Resampling.LANCZOS)
            bg = Image.new("RGBA", (tile_w, tile_h), (42, 45, 56, 255))
            bg.alpha_composite(thumb, ((tile_w - thumb.width) // 2, (tile_h - thumb.height) // 2))
            canvas.paste(bg.convert("RGB"), (x0, y0))
        else:
            draw.rectangle([x0, y0, x0 + tile_w, y0 + tile_h], fill="#2a2d38")
            msg = "(clear)" if t.get("kind") == "clear" else "no preview"
            draw.text((x0 + tile_w // 2 - 34, y0 + tile_h // 2 - 10), msg, fill="#9ca3af", font=badge_font)

        idx_text = f"#{t['index']}"
        if t.get("kind") == "custom":
            idx_text += " ★"
        if selected:
            idx_text += " ✓"
        bbox = draw.textbbox((0, 0), idx_text, font=badge_font)
        bw, bh = bbox[2] - bbox[0] + 14, bbox[3] - bbox[1] + 8
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + bw, y0 + 4 + bh], fill="#0284c7" if selected else "#111827")
        draw.text((x0 + 11, y0 + 7), idx_text, fill="#ffffff", font=badge_font)

        name = str(t.get("name") or "")
        if len(name) > 26:
            name = name[:25] + "…"
        draw.text((x0 + 6, y0 + tile_h + 8), name, fill="#e5e7eb", font=label_font)

    return canvas


def make_multiview_grid(panels: list[tuple[str, Image.Image]], *, max_panel_side: int = 560, cols: int | None = None) -> Image.Image:
    if len(panels) == 1:
        return panels[0][1]
    n = len(panels)
    if cols is None:
        cols = 2 if n <= 4 else (3 if n <= 9 else 4)
    rows = math.ceil(n / cols)

    resized = []
    for label, im in panels:
        copy = im.convert("RGB")
        copy.thumbnail((max_panel_side, max_panel_side), Image.Resampling.LANCZOS)
        resized.append((label, copy))

    cell_w = max(im.width for _, im in resized)
    cell_h = max(im.height for _, im in resized)
    pad = 6
    canvas = Image.new("RGB", (cols * (cell_w + pad) + pad, rows * (cell_h + pad) + pad), "#18191e")
    draw = ImageDraw.Draw(canvas)
    font = _font(15 if cols >= 3 else 17)

    for i, (label, im) in enumerate(resized):
        r, c = divmod(i, cols)
        x0 = pad + c * (cell_w + pad)
        y0 = pad + r * (cell_h + pad)
        canvas.paste(im, (x0 + (cell_w - im.width) // 2, y0 + (cell_h - im.height) // 2))
        bbox = draw.textbbox((0, 0), label, font=font)
        bw, bh = bbox[2] - bbox[0] + 12, bbox[3] - bbox[1] + 6
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + bw, y0 + 4 + bh], fill="#111827")
        draw.text((x0 + 10, y0 + 6), label, fill="#f9fafb", font=font)

    return canvas


def make_pose_compare_grid(
    base_frames: list[tuple[str, Image.Image]],
    new_frames: list[tuple[str, Image.Image]],
    *,
    max_panel_side: int = 380,
) -> Image.Image:
    """Pair each baseline pose frame side-by-side with its matching new pose frame."""
    pairs = []
    for (name, bim), (_, nim) in zip(base_frames, new_frames):
        b = bim.convert("RGB")
        n = nim.convert("RGB")
        b.thumbnail((max_panel_side, max_panel_side), Image.Resampling.LANCZOS)
        n = n.resize(b.size, Image.Resampling.LANCZOS)
        pair = Image.new("RGB", (b.width * 2 + 2, b.height), "#38bdf8")
        pair.paste(b, (0, 0))
        pair.paste(n, (b.width + 2, 0))
        pairs.append((f"{name} (Old | New)", pair))
    return make_multiview_grid(pairs, max_panel_side=max_panel_side * 2 + 2, cols=2)


# ---------- Measurement & Hair/Accessory Visual Annotations ----------


def annotate_landmarks(
    img: Image.Image,
    points: dict[str, list[float]],
    silhouette_widths: list[dict] | None = None,
    summary_lines: list[str] | None = None,
) -> Image.Image:
    canvas = img.convert("RGB").copy()
    draw = ImageDraw.Draw(canvas)
    fnt = _font(14)

    # Lower-face multi-height horizontal width bars
    for row in silhouette_widths or []:
        if row.get("width_px") is None:
            continue
        y, xl, xr = row["y"], row["x_left"], row["x_right"]
        draw.line([(xl, y), (xr, y)], fill="#22c55e", width=2)
        draw.ellipse([xl - 3, y - 3, xl + 3, y + 3], fill="#22c55e")
        draw.ellipse([xr - 3, y - 3, xr + 3, y + 3], fill="#22c55e")
        lbl = f"{row['width_px']:.1f}px"
        if row.get("ratio_d0") is not None:
            lbl += f" ({row['ratio_d0']:.2f}D)"
        draw.text((xr + 6, y - 8), lbl, fill="#22c55e", font=fnt)

    # Pupil line if both pupils present
    if "left.pupil" in points and "right.pupil" in points:
        draw.line([tuple(points["left.pupil"]), tuple(points["right.pupil"])], fill="#38bdf8", width=2)

    # Landmark markers
    for name, xy in points.items():
        x, y = xy[0], xy[1]
        col = "#38bdf8" if "pupil" in name else ("#f43f5e" if "canthus" in name or "eye" in name else "#f59e0b")
        draw.ellipse([x - 5, y - 5, x + 5, y + 5], outline=col, width=2)
        draw.line([(x - 8, y), (x + 8, y)], fill=col, width=1)
        draw.line([(x, y - 8), (x, y + 8)], fill=col, width=1)
        draw.text((x + 8, y - 10), name, fill=col, font=fnt)

    if summary_lines:
        box_h = 12 + len(summary_lines) * 20
        draw.rectangle([8, 8, 380, 8 + box_h], fill="#111827")
        for i, line in enumerate(summary_lines):
            draw.text((16, 14 + i * 20), line, fill="#f9fafb", font=fnt)
    return canvas


def annotate_hair_or_accessory(
    img: Image.Image,
    screen_points: list[list[float]],
    axes_2d: dict | None,
    title: str,
) -> Image.Image:
    """Highlight a selected hair strand (curve + numbered control points) or accessory + XYZ direction arrows."""
    canvas = img.convert("RGB").copy()
    draw = ImageDraw.Draw(canvas)
    fnt = _font(15)

    # Draw strand polyline + numbered control points
    if len(screen_points) >= 2:
        pts = [tuple(p) for p in screen_points]
        draw.line(pts, fill="#facc15", width=4)
    for i, (x, y) in enumerate(screen_points):
        r = 6
        draw.ellipse([x - r, y - r, x + r, y + r], fill="#0284c7", outline="#ffffff", width=2)
        draw.text((x + 8, y - 8), f"#{i}", fill="#facc15", font=fnt)

    # Draw colored +X / +Y / +Z movement direction arrows
    if axes_2d and "origin" in axes_2d:
        ox, oy = axes_2d["origin"]
        for axis, col, lbl in (("x", "#ef4444", "+X"), ("y", "#22c55e", "+Y"), ("z", "#3b82f6", "+Z")):
            if axis in axes_2d:
                tx, ty = axes_2d[axis]
                draw.line([(ox, oy), (tx, ty)], fill=col, width=3)
                draw.ellipse([tx - 4, ty - 4, tx + 4, ty + 4], fill=col)
                draw.text((tx + 6, ty - 8), lbl, fill=col, font=fnt)

    bb = draw.textbbox((0, 0), title, font=fnt)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    by0 = max(8, canvas.height - th - 18)
    draw.rectangle([8, by0, 22 + tw, by0 + th + 10], fill="#111827")
    draw.text((14, by0 + 3), title, fill="#facc15", font=fnt)
    return canvas
