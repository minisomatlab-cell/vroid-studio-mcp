"""Image stitching helpers tailored for multimodal AI agents (contact sheets & multi-view grids)."""

from __future__ import annotations

import base64
import io
import math
from PIL import Image, ImageDraw, ImageFont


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
    out.save(buf, "PNG", compress_level=3)
    return buf.getvalue(), out.size


def to_b64_png(im: Image.Image, max_side: int | None = 1280) -> tuple[str, tuple[int, int]]:
    raw, size = to_png_bytes(im, max_side=max_side)
    return base64.b64encode(raw).decode("ascii"), size


def make_contact_sheet(
    tiles: list[dict],
    *,
    tile_w: int = 240,
    tile_h: int = 240,
    cols: int | None = None,
) -> Image.Image:
    """Stitch up to 16 preset thumbnails into one numbered grid image.

    Each tile dict: {index: int, name: str, kind: str, selected: bool, image: Image | None}
    """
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
        draw.rectangle([x0 - 2, y0 - 2, x0 + tile_w + 1, y0 + tile_h + label_h + 1], fill="#252730", outline=border_col, width=2 if selected else 1)

        im = t.get("image")
        if im is not None:
            thumb = im.convert("RGBA")
            thumb.thumbnail((tile_w, tile_h), Image.Resampling.LANCZOS)
            bg = Image.new("RGBA", (tile_w, tile_h), (42, 45, 56, 255))
            bg.alpha_composite(thumb, ((tile_w - thumb.width) // 2, (tile_h - thumb.height) // 2))
            canvas.paste(bg.convert("RGB"), (x0, y0))
        else:
            # Clear slot or missing thumbnail placeholder
            draw.rectangle([x0, y0, x0 + tile_w, y0 + tile_h], fill="#2a2d38")
            msg = "(clear)" if t.get("kind") == "clear" else "no preview"
            draw.text((x0 + tile_w // 2 - 34, y0 + tile_h // 2 - 10), msg, fill="#9ca3af", font=badge_font)

        # Prominent top-left #index badge
        idx_text = f"#{t['index']}"
        if t.get("kind") == "custom":
            idx_text += " ★"
        if selected:
            idx_text += " ✓"
        bbox = draw.textbbox((0, 0), idx_text, font=badge_font)
        bw, bh = bbox[2] - bbox[0] + 14, bbox[3] - bbox[1] + 8
        badge_bg = "#0284c7" if selected else "#111827"
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + bw, y0 + 4 + bh], fill=badge_bg)
        draw.text((x0 + 11, y0 + 7), idx_text, fill="#ffffff", font=badge_font)

        # Bottom name caption
        name = str(t.get("name") or "")
        if len(name) > 26:
            name = name[:25] + "…"
        draw.text((x0 + 6, y0 + tile_h + 8), name, fill="#e5e7eb", font=label_font)

    return canvas


def make_multiview_grid(panels: list[tuple[str, Image.Image]], *, max_panel_side: int = 560) -> Image.Image:
    """Stitch 2..6 labeled camera renders into a single crisp comparison grid."""
    if len(panels) == 1:
        return panels[0][1]
    n = len(panels)
    cols = 2 if n <= 4 else 3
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
    font = _font(17)

    for i, (label, im) in enumerate(resized):
        r, c = divmod(i, cols)
        x0 = pad + c * (cell_w + pad)
        y0 = pad + r * (cell_h + pad)
        canvas.paste(im, (x0 + (cell_w - im.width) // 2, y0 + (cell_h - im.height) // 2))
        bbox = draw.textbbox((0, 0), label, font=font)
        bw, bh = bbox[2] - bbox[0] + 14, bbox[3] - bbox[1] + 8
        draw.rectangle([x0 + 6, y0 + 6, x0 + 6 + bw, y0 + 6 + bh], fill="#111827")
        draw.text((x0 + 13, y0 + 9), label, fill="#f9fafb", font=font)

    return canvas
