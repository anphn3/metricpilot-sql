"""docs/assets/demo-preview.gif: a few moments of the walkthrough, for the README. GitHub plays no video there.

The frames come out of the recording itself, captions included, with the encoder that Playwright brings along. After a
new recording, look at the result: the moments are chosen by hand.

    python -m scripts.preview_gif
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageChops

from metricpilot.settings import PROJECT_ROOT

ASSETS = PROJECT_ROOT / "docs" / "assets"
# Seconds, each near the end of its caption. The answer comes first: it is all that people see who have animations off.
MOMENTS = (10, 16, 30, 40, 44, 52, 56, 66, 74, 80)
SHOWN_MS = 2800
WIDTH = 1200
GREYS, TINTS = 40, 24


def encoder() -> Path:
    """Where `npx playwright install` puts its ffmpeg."""
    homes = (Path.home() / place for place in ("AppData/Local", ".cache", "Library/Caches"))
    browsers = [
        Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")),
        *(home / "ms-playwright" for home in homes),
    ]
    found = [program for folder in browsers for program in sorted(folder.glob("ffmpeg-*/ffmpeg*"))]
    if not found:
        raise SystemExit("There is no encoder. Run: cd web && npx playwright install ffmpeg")
    return found[-1]


def frame(program: Path, second: int, folder: Path) -> Image.Image:
    target = folder / f"{second}.png"
    source = ASSETS / "demo-walkthrough.webm"
    options = ["-loglevel", "error", "-ss", str(second), "-i", str(source), "-frames:v", "1", str(target)]
    subprocess.run([str(program), *options], check=True)
    with Image.open(target) as image:
        small = image.convert("RGB").resize(
            (WIDTH, image.height * WIDTH // image.width), Image.Resampling.LANCZOS
        )
    return few_colours(small)


def few_colours(image: Image.Image) -> Image.Image:
    """The page is black, white and grey, and a few words in it are green, red or amber. The recording is lossy, though:
    white is full of faint specks and every grey has a tint. So greys become greys, and the rest of the palette is made
    from the pixels that have a colour, or the few that say "genuine" and "refused" would lose theirs."""
    bright = image.point(lambda value: 255 if value > 247 else value)
    red, green, blue = bright.split()
    high = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    low = ImageChops.darker(ImageChops.darker(red, green), blue)
    coloured = ImageChops.subtract(high, low).point(lambda spread: 255 if spread > 24 else 0)
    only_colours = Image.composite(bright, Image.new("RGB", image.size, "white"), coloured)
    tints = only_colours.quantize(TINTS, method=Image.Quantize.MAXCOVERAGE).getpalette() or []
    greys = [level * 255 // (GREYS - 1) for level in range(GREYS) for _ in "rgb"]
    palette = Image.new("P", (1, 1))
    palette.putpalette([*greys, *tints[: 3 * TINTS]])
    clean = Image.composite(bright, bright.convert("L").convert("RGB"), coloured)
    return clean.quantize(palette=palette, dither=Image.Dither.NONE)


def main() -> int:
    program = encoder()
    with tempfile.TemporaryDirectory() as folder:
        frames = [frame(program, second, Path(folder)) for second in MOMENTS]
    target = ASSETS / "demo-preview.gif"
    frames[0].save(target, save_all=True, append_images=frames[1:], duration=SHOWN_MS, loop=0, optimize=True)
    print(f"{target.name}: {len(frames)} frames, {target.stat().st_size / 2**20:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
