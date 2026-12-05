"""Uygulama simgesini üretir: petrol mavisi zemin üzerinde açık renkli saat kadranı."""
import math
from pathlib import Path

from PIL import Image, ImageDraw

SCALE = 4  # Kenarları yumuşatmak için büyük çizilip küçültülür.
SIZE = 256 * SCALE
BACKGROUND = (28, 95, 107, 255)
BRASS = (201, 218, 217, 255)
INK = (255, 255, 255, 255)


def _hand(draw: ImageDraw.ImageDraw, angle: float, length: float, width: int, color) -> None:
    center = SIZE / 2
    x = center + length * math.sin(math.radians(angle))
    y = center - length * math.cos(math.radians(angle))
    draw.line((center, center, x, y), fill=color, width=width)
    draw.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=color)


def main() -> None:
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    margin = 10 * SCALE
    draw.rounded_rectangle((margin, margin, SIZE - margin, SIZE - margin), radius=48 * SCALE, fill=BACKGROUND)
    center = SIZE / 2
    radius = 88 * SCALE
    draw.ellipse((center - radius, center - radius, center + radius, center + radius),
                 outline=BRASS, width=10 * SCALE)
    for hour in range(12):
        angle = math.radians(hour * 30)
        outer, inner = radius - 18 * SCALE, radius - (34 if hour % 3 == 0 else 26) * SCALE
        draw.line((center + inner * math.sin(angle), center - inner * math.cos(angle),
                   center + outer * math.sin(angle), center - outer * math.cos(angle)),
                  fill=BRASS, width=(7 if hour % 3 == 0 else 4) * SCALE)
    _hand(draw, 305, 40 * SCALE, 9 * SCALE, INK)
    _hand(draw, 60, 58 * SCALE, 6 * SCALE, INK)
    dot = 8 * SCALE
    draw.ellipse((center - dot, center - dot, center + dot, center + dot), fill=BRASS)
    image = image.resize((256, 256), Image.Resampling.LANCZOS)
    target = Path(__file__).parent / "saat.ico"
    image.save(target, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    image.save(Path(__file__).parent.parent / "saat" / "web" / "static" / "favicon.png")


if __name__ == "__main__":
    main()
