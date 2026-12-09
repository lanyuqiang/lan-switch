"""生成应用图标 app.ico (Windows 打包用)."""

from pathlib import Path

from PIL import Image, ImageDraw

img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
draw = ImageDraw.Draw(img)
draw.rounded_rectangle((24, 56, 232, 200), radius=28, outline=(26, 158, 117, 255), width=16)
draw.rectangle((72, 88, 184, 168), fill=(26, 158, 117, 255))
draw.line((128, 24, 128, 56), fill=(26, 158, 117, 255), width=16)
draw.ellipse((120, 8, 136, 24), fill=(26, 158, 117, 255))

out = Path(__file__).resolve().parent / "app.ico"
img.save(out, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print(f"icon written: {out}")
