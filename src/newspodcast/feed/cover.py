"""Auto-generated 1400x1400 PNG podcast cover art using Pillow."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = [
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/System/Library/Fonts/Supplemental/AppleGothic.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def ensure_cover_image(
    path: Path,
    title: str,
    subtitle: str,
    accent_color: tuple[int, int, int],
) -> Path:
    """Create a 1400x1400 podcast cover PNG if it does not already exist."""
    if path.exists():
        return path

    path.parent.mkdir(parents=True, exist_ok=True)
    size = 1400
    img = Image.new("RGB", (size, size), color=(18, 22, 34))
    draw = ImageDraw.Draw(img)

    # Subtle vertical gradient
    r_acc, g_acc, b_acc = accent_color
    for y in range(size):
        ratio = y / size
        r = int(16 + ratio * (r_acc * 0.25))
        g = int(20 + ratio * (g_acc * 0.25))
        b = int(32 + ratio * (b_acc * 0.25))
        draw.line([(0, y), (size, y)], fill=(r, g, b))

    # Accent card border & badge
    margin = 100
    draw.rounded_rectangle(
        [(margin, margin), (size - margin, size - margin)],
        radius=64,
        outline=accent_color,
        width=10,
        fill=(24, 29, 44),
    )

    # Decorative sound wave bars
    bar_heights = [120, 220, 320, 180, 280, 360, 210, 140]
    bar_width = 36
    gap = 28
    total_w = len(bar_heights) * bar_width + (len(bar_heights) - 1) * gap
    start_x = (size - total_w) // 2
    base_y = 520
    for idx, bh in enumerate(bar_heights):
        x0 = start_x + idx * (bar_width + gap)
        draw.rounded_rectangle(
            [(x0, base_y - bh // 2), (x0 + bar_width, base_y + bh // 2)],
            radius=18,
            fill=accent_color,
        )

    title_font = _load_font(86)
    sub_font = _load_font(44)
    badge_font = _load_font(34)

    draw.text((size // 2, 210), "DAILY PODCAST", fill=accent_color, font=badge_font, anchor="mm")
    draw.text((size // 2, 850), title[:24], fill=(245, 247, 250), font=title_font, anchor="mm")
    draw.text((size // 2, 970), subtitle[:36], fill=(185, 195, 212), font=sub_font, anchor="mm")

    img.save(path, format="PNG")
    return path
