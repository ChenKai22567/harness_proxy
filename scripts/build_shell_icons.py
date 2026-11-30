"""Rebuild Harness's Windows shell assets with pixel-aligned small icon frames."""
import io
import struct
from pathlib import Path

from PIL import Image, ImageDraw

ASSETS = Path(__file__).resolve().parents[1] / "assets"
SIZES = (16, 20, 24, 28, 32, 36, 40, 44, 48, 56, 60, 64, 72, 80, 96, 128, 256)


def small_mark(size):
    # Stroke boundaries fall on full pixels; only curves and the elbow use AA.
    scale = 8
    side = size * scale
    image = Image.new("RGBA", (side, side))
    draw = ImageDraw.Draw(image)
    def box(x1, y1, x2, y2):
        return (round(x1 * scale), round(y1 * scale), round(x2 * scale) - 1, round(y2 * scale) - 1)

    inset = 0 if size <= 32 else 1
    draw.rounded_rectangle(box(inset, inset, size - inset, size - inset),
                           radius=round(size * scale * .22), fill="#4941C3")
    stroke = max(2, round(size * .12))
    x = round(size * .27)
    end = size - x - stroke
    y = round(size * .22)
    bottom = size - y
    # The chassis and terminals use more of the frame than the large artwork.
    nodes = ((x, y, True), (end, y, False), (x, bottom - stroke, False), (end, bottom - stroke, True))
    for left in (x, end):
        draw.rectangle(box(left, y, left + stroke, bottom), fill="white")
    mid = size // 2
    draw.line([(round(v * scale), round(w * scale)) for v, w in
               ((x + stroke / 2, mid - stroke / 2), (mid - stroke / 2, mid - stroke / 2),
                (mid + stroke / 2, mid + stroke / 2), (end + stroke / 2, mid + stroke / 2))],
              fill="white", width=stroke * scale, joint="curve")
    for left, top, hollow in nodes:
        cx, cy = left + stroke / 2, top + stroke / 2
        radius = max(1.55, size * .077)
        draw.ellipse(box(cx - radius, cy - radius, cx + radius, cy + radius), fill="white")
        if hollow and size >= 24:
            hole = max(.75, round(size * .030 * 2) / 2)
            draw.ellipse(box(cx - hole, cy - hole, cx + hole, cy + hole), fill="#4941C3")
    return image.resize((size, size), Image.Resampling.LANCZOS)


def main():
    with Image.open(ASSETS / "icon.png") as original:
        master = original.convert("RGBA")
    entries, payloads = [], []
    offset = 6 + 16 * len(SIZES)
    for size in SIZES:
        frame = small_mark(size) if size <= 64 else master.resize((size, size), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        frame.save(out, format="PNG", optimize=True)
        data = out.getvalue()
        entries.append(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
        payloads.append(data)
        offset += len(data)
        if size == 32:
            (ASSETS / "tray_icon.png").write_bytes(data)
    (ASSETS / "icon.ico").write_bytes(struct.pack("<HHH", 0, 1, len(SIZES)) + b"".join(entries + payloads))


if __name__ == "__main__":
    main()
