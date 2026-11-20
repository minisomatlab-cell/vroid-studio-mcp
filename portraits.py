"""Pillow-only reference registration, annotated measurements and compact proof sheets."""

import io
import math
from pathlib import Path
import shutil
import subprocess

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageStat
from imaging import _font


def reference_frame(path, frame=None, seconds=None, crop=None):
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"Missing reference: {path}")
    try:
        with Image.open(path) as src:
            if frame is not None:
                src.seek(frame)
            image = ImageOps.exif_transpose(src).convert("RGB")
    except (Image.UnidentifiedImageError, OSError) as error:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise ValueError("Video frame extraction requires an existing ffmpeg on PATH") from error
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error"]
        if seconds is not None:
            cmd += ["-ss", str(seconds)]
        cmd += ["-i", str(path)]
        if frame is not None:
            cmd += ["-vf", f"select=eq(n\\,{int(frame)})"]
        cmd += ["-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"]
        out = subprocess.run(cmd, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if out.returncode or not out.stdout:
            raise ValueError("Frame unavailable: " + out.stderr.decode(errors="replace")[-500:])
        image = Image.open(io.BytesIO(out.stdout)).convert("RGB")
    return image.crop(crop) if crop else image


def find_pupils(image):
    """Rank bilateral dark discs against their local surround at multiple eye sizes."""
    small = image.copy()
    small.thumbnail((320, 320), Image.Resampling.LANCZOS)
    w, h = small.size
    lum = ImageOps.grayscale(small)
    candidates = []
    for rad in sorted({max(2, round(min(w, h) * f)) for f in (0.009, 0.016, 0.026, 0.043)}):
        inside = lum.filter(ImageFilter.GaussianBlur(rad * 0.55)).load()
        around = lum.filter(ImageFilter.GaussianBlur(rad * 2.3)).load()
        peaks = []
        for y in range(rad * 2, h - rad * 2, max(1, rad // 2)):
            for x in range(rad * 2, w - rad * 2, max(1, rad // 2)):
                val = inside[x, y]
                contrast = around[x, y] - val
                if contrast < 13:
                    continue
                left, right = inside[x - rad * 2, y], inside[x + rad * 2, y]
                down = inside[x, y + rad * 2]
                score = contrast + 0.25 * min(left - val, right - val) + 0.22 * (down - val)
                if score > 22:
                    peaks.append((score, x, y, rad))
        kept = []
        for peak in sorted(peaks, reverse=True):
            _, x, y, _ = peak
            if all((x - p[1]) ** 2 + (y - p[2]) ** 2 > (1.8 * rad) ** 2 for p in kept):
                kept.append(peak)
                if len(kept) == 40:
                    break
        candidates.extend(kept)
    rgb = small.convert("RGB").load()

    def skin(x, y):
        if not (0 <= x < w and 0 <= y < h):
            return 0.0
        r, g, b = rgb[int(x), int(y)]
        # Chromatic support from the bridge and cheeks rejects paired shirt straps,
        # text, and many highlights. Keep the darkness detector usable on grayscale.
        if max(r, g, b) < 39 or min(r, g, b) > 249:
            return 0.0
        chroma = min(1.0, max(0.0, (r - g + 3) / 13)) * min(1.0, max(0.0, (r - b + 6) / 14))
        return chroma if r - g < 85 and g - b < 75 else 0.0

    best = None
    for a in candidates:
        for b in candidates:
            sa, x1, y1, r1 = a
            sb, x2, y2, r2 = b
            gap = x2 - x1
            if not 3 * max(r1, r2) < gap < min(0.70 * w, 19 * min(r1, r2)) or abs(y2 - y1) > gap * 0.75:
                continue
            midx, midy = (x1 + x2) // 2, (y1 + y2) // 2
            if midy + gap * 0.36 >= h:
                continue
            bridge = lum.getpixel((midx, int(midy + 0.35 * gap)))
            score = min(sa, sb) + 0.25 * max(sa, sb) - 0.48 * abs(sa - sb) - 80 * abs(y2 - y1) / gap
            dy = y2 - y1
            support = (
                sum(
                    skin(midx + u * gap - v * dy, midy + u * dy + v * gap)
                    for u in (-0.62, -0.35, 0, 0.35, 0.62)
                    for v in (0.19, 0.30, 0.43)
                )
                / 15
            )
            score += 115 * support + 60 * abs(dy) / gap
            score -= 8 * abs(math.log(gap / (7 * (r1 + r2) / 2))) + 8 * abs(r1 - r2) / min(r1, r2)
            score += 0.10 * (bridge - (lum.getpixel((x1, y1)) + lum.getpixel((x2, y2))) / 2)
            if best is None or score > best[0]:
                best = score, a, b
    if best is None:
        raise ValueError("Could not locate two pupils. Crop to one face or pass pupils=[[x1,y1],[x2,y2]].")
    return [[round(p[1] * image.width / w, 2), round(p[2] * image.height / h, 2)] for p in best[1:]]


def align(image, source, target, size):
    source, target = [sorted(pair, key=lambda p: p[0]) for pair in (source, target)]
    p, q = [complex(*pt) for pt in source]
    a, b = [complex(*pt) for pt in target]
    if min(abs(a - b), abs(p - q)) < 2:
        raise ValueError("Pupils must be at least two pixels apart")
    k = (q - p) / (b - a)
    offset = p - k * a
    return image.transform(
        size,
        Image.Transform.AFFINE,
        (k.real, -k.imag, offset.real, k.imag, k.real, offset.imag),
        Image.Resampling.BICUBIC,
        fillcolor=(210, 212, 218),
    )


def measures(marks, scale):
    pairs = {"pupil_distance": ("pupil_l", "pupil_r"), "lip_width": ("mouth_l", "mouth_r")}
    for side in ("l", "r"):
        pairs["eye_width_" + side] = ("outer_" + side, "inner_" + side)
        pairs["eye_height_" + side] = ("upper_" + side, "lower_" + side)
    for height in (40, 65, 84):
        pairs[f"face_width_{height}"] = (f"face_{height}_l", f"face_{height}_r")
    metrics = {}
    for k, (a, b) in pairs.items():
        if a in marks and b in marks:
            px = abs(marks[a][1] - marks[b][1]) if k.startswith("eye_height") else math.dist(marks[a], marks[b])
            metrics[k] = {"px": round(px, 3), "ipd": round(px / scale, 5)}
    return metrics


def annotate(image, marks):
    out = image.copy()
    draw = ImageDraw.Draw(out)
    for i, (name, (x, y)) in enumerate(marks.items()):
        color = "#40ffe7" if "pupil" in name or "inner" in name else "#ffd966"
        draw.ellipse((x - 2.2, y - 2.2, x + 2.2, y + 2.2), fill=color, outline="#272536")
        if name.endswith("_l") and name.startswith("face_") and name[:-2] + "_r" in marks:
            draw.line((x, y, *marks[name[:-2] + "_r"]), fill=color)
        if name in ("chin", "pupil_l", "outer_r", "mouth_r") or (not name.endswith(("_l", "_r"))):
            draw.text((x + 4, y + 3), name, font=_font(11), fill=color, stroke_width=1, stroke_fill="#282336")
    return out


def grid(rows, columns=None, limit=400):
    columns = columns or min(4, len(rows))
    w, h = rows[0][1].size
    factor = min(1, limit / max(w, h))
    w, h = max(1, int(w * factor)), max(1, int(h * factor))
    sheet = Image.new("RGB", (w * columns, (h + 24) * math.ceil(len(rows) / columns)), (34, 35, 40))
    draw = ImageDraw.Draw(sheet)
    for i, (name, im) in enumerate(rows):
        x, y = i % columns * w, i // columns * (h + 24)
        sheet.paste(ImageOps.contain(im, (w, h), Image.Resampling.LANCZOS), (x, y + 24))
        draw.text((x + 7, y + 3), name, font=_font(14), fill="white")
    return sheet


def compare_board(old, new, folder, reference=None, title="Baseline", marks=None):
    folder.mkdir(parents=True, exist_ok=True)
    toggle = folder / "switch.apng"
    old.save(toggle, format="PNG", save_all=True, append_images=[new], duration=600, loop=0, disposal=0, blend=0)
    rows = [(title, old), ("Current", new), ("50% overlay", Image.blend(old, new, 0.5))]
    if reference:
        rows += [("Reference aligned", reference), ("Reference / current", Image.blend(reference, new, 0.5))]
    box = (0, 0, new.width, new.height)
    if marks and "chin" in marks and "pupil_r" in marks:
        x, y = marks["pupil_l"]
        x2, y2 = marks["pupil_r"]
        ipd = max(8, math.hypot(x2 - x, y2 - y))
        cx = (x + x2) / 2
        box = (
            round(cx - 1.20 * ipd),
            round(min(y, y2) - 0.75 * ipd),
            round(cx + 1.20 * ipd),
            round(marks["chin"][1] + 0.15 * ipd),
        )
        if box[2] > box[0] and box[3] > box[1]:
            if reference:
                rows.append(
                    (
                        "Eye detail",
                        ImageOps.fit(
                            new.crop(
                                (
                                    round(x - 0.60 * ipd),
                                    round(y - 0.40 * ipd),
                                    round(x + 0.60 * ipd),
                                    round(y + 0.40 * ipd),
                                )
                            ),
                            (box[2] - box[0], box[3] - box[1]),
                            Image.Resampling.LANCZOS,
                        ),
                    )
                )
            rows = [(name, img if name == "Eye detail" else img.crop(box)) for name, img in rows]
    sheet = grid(rows, 3, 440)
    w = sheet.width // 3
    h = sheet.height // math.ceil(len(rows) / 3) - 24
    # Account for the MCP transport resizing unusually tall/wide sheets.
    factor = min(1, 1400 / max(sheet.size))
    rect = [round(v * factor) for v in (w, 24, 2 * w, h + 24)]
    return {
        "switch_path": str(toggle),
        "panels": [t for t, _ in rows],
        "current_panel": {"rect": rect, "portrait_rect": list(box)},
    }, sheet


def change_pixels(before, after):
    diff = ImageChops.difference(before.convert("RGB"), after.convert("RGB"))
    high = ImageChops.lighter(ImageChops.lighter(*diff.split()[:2]), diff.split()[2])
    return sum(high.histogram()[5:])
