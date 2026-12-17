"""Makes the icons again from framefork.png: uv run --no-project --python 3.12 --with pillow==12.0.0 icons/make.py

Run it only if framefork.png changes, and commit the results. The sync takes the finished files, because another version of Pillow may write other bytes."""
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
original = Image.open(HERE / "framefork.png")
# 16 pixels for a tab, 32 for a tab on a sharp screen, 48 for shortcuts and search results. The prongs of the fork merge at 16 pixels if the whole logo is
# scaled down, so that picture shows only the part around them.
tab = original.crop((80, 5, 320, 245)).resize((16, 16), Image.Resampling.LANCZOS)
sharp, large = (original.resize((size, size), Image.Resampling.LANCZOS) for size in (32, 48))
large.save(HERE / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)], append_images=[tab, sharp])
# iOS shows transparent parts black and cuts off the corners, so this one has a white background and a margin.
logo = original.resize((164, 164), Image.Resampling.LANCZOS)
touch = Image.new("RGB", (180, 180), "white")
touch.paste(logo, (8, 8), logo)
touch.quantize(256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(HERE / "apple-touch-icon.png", optimize=True)
