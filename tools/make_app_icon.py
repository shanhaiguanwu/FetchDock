"""Build the monochrome desktop icon; Pillow is only needed to regenerate assets."""

from pathlib import Path

from PIL import Image, ImageDraw


OUT = Path(__file__).resolve().parents[1] / "fetchdock" / "assets"


def make_icon(size):
    scale = size * 4 / 96
    image = Image.new("RGBA", (size * 4, size * 4))
    draw = ImageDraw.Draw(image)
    box = tuple(round(v * scale) for v in (5, 5, 91, 91))
    draw.rounded_rectangle(box, radius=round(23 * scale), fill="black",
                           outline="#A0A0A0", width=max(1, round(scale)))

    def line(points, width):
        points = [(round(x * scale), round(y * scale)) for x, y in points]
        draw.line(points, fill="white", width=round(width * scale), joint="curve")

    line(((48, 21), (48, 59)), 7)
    line(((32, 46), (48, 62), (64, 46)), 7)
    line(((29, 27), (29, 38)), 5)
    line(((67, 27), (67, 38)), 5)
    line(((27, 66), (27, 75), (69, 75), (69, 66)), 5)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def main():
    OUT.mkdir(exist_ok=True)
    icon = make_icon(256)
    icon.save(OUT / "app-icon.png")
    icon.save(OUT / "app-icon.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
    assert icon.getbbox() and icon.getpixel((0, 0))[3] == 0
    with Image.open(OUT / "app-icon.ico") as saved:
        assert {(16, 16), (32, 32), (256, 256)} <= saved.ico.sizes()
    print("Created assets/app-icon.png and assets/app-icon.ico (7 sizes)")


if __name__ == "__main__":
    main()
