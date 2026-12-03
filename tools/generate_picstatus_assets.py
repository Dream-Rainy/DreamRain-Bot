# SPDX-FileCopyrightText: 2026 DreamRain
# SPDX-License-Identifier: MIT

"""Draw the original default images used by PicStatus."""

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps


DEFAULT_ASSETS = (
    Path(__file__).resolve().parents[1] / "src/plugins/nonebot_plugin_picstatus/res/assets"
)


def draw_avatar() -> Image.Image:
    image = Image.new("RGB", (500, 500), "#23394e")
    draw = ImageDraw.Draw(image)
    draw.ellipse((52, 52, 448, 448), fill="#345673")
    draw.ellipse((64, 64, 436, 436), outline="#507593", width=4)
    pulse = [
        (105, 254),
        (163, 254),
        (198, 197),
        (240, 307),
        (280, 224),
        (309, 254),
        (395, 254),
    ]
    draw.line(pulse, fill="#dbf4fa", width=20, joint="curve")
    return image.resize((250, 250), Image.Resampling.LANCZOS)


def draw_background() -> Image.Image:
    gradient = Image.linear_gradient("L").resize((1004, 1401), Image.Resampling.BICUBIC)
    return ImageOps.colorize(gradient, "#879eb2", "#d4dee6")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_ASSETS)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    for filename, draw in (("default_avatar.webp", draw_avatar), ("default_bg.webp", draw_background)):
        with draw() as image:
            image.save(args.output_dir / filename, format="WEBP", lossless=True)


if __name__ == "__main__":
    main()
