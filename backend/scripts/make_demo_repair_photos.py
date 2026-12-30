"""Create synthetic demo photos for the Extension 4 repair check.

Usage:  python scripts/make_demo_repair_photos.py LAT LON [OUT_DIR]

LAT/LON is the position of the complaint you will test with. The script writes:
  before.jpg           the broken site, taken at the complaint position
  after_plausible.jpg  the same site after repair: right place, taken just now
  after_reused.jpg     a re-saved, slightly smaller copy of before.jpg (a reused photo)
  after_elsewhere.jpg  a different scene, taken about 2 km away (a mismatched place)

These are stand-ins. For the real demo, replace them with your own photos.
"""

from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

IST = timezone(timedelta(hours=5, minutes=30))


def _scene(seed: int, size=(960, 720)) -> Image.Image:
    rng = random.Random(seed)
    img = Image.new("RGB", size, (rng.randrange(70, 190),) * 3)
    draw = ImageDraw.Draw(img)
    for _ in range(55):
        x, y = rng.randrange(size[0]), rng.randrange(size[1])
        draw.rectangle(
            [x, y, x + rng.randrange(30, 260), y + rng.randrange(30, 200)],
            fill=tuple(rng.randrange(256) for _ in range(3)),
        )
    return img


def _dms(value: float):
    value = abs(value)
    deg = int(value)
    minutes = int((value - deg) * 60)
    seconds = round(((value - deg) * 60 - minutes) * 60 * 1000)
    return ((deg, 1), (minutes, 1), (seconds, 1000))


def _save(img: Image.Image, path: Path, lat: float, lon: float, taken: datetime) -> None:
    exif = Image.Exif()
    exif[271], exif[272] = "DemoCam", "Field 1"
    ifd = exif.get_ifd(0x8769)
    ifd[36867] = taken.astimezone(IST).strftime("%Y:%m:%d %H:%M:%S")
    ifd[36880] = "+05:30"
    gps = exif.get_ifd(0x8825)
    gps[1], gps[3] = ("N" if lat >= 0 else "S"), ("E" if lon >= 0 else "W")
    gps[2] = tuple(a / b for a, b in _dms(lat))
    gps[4] = tuple(a / b for a, b in _dms(lon))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=90, exif=exif)
    path.write_bytes(buf.getvalue())


def main() -> None:
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    lat, lon = float(sys.argv[1]), float(sys.argv[2])
    out = Path(sys.argv[3] if len(sys.argv) > 3 else "demo_repair_photos")
    out.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)

    before = _scene(1)
    after = before.copy()
    draw = ImageDraw.Draw(after)  # the "repair": a clean patch over part of the site
    draw.rectangle([300, 300, 640, 560], fill=(95, 95, 98))
    _save(before, out / "before.jpg", lat, lon, now - timedelta(hours=20))
    _save(after, out / "after_plausible.jpg", lat, lon, now - timedelta(minutes=10))

    reused = before.resize((int(before.width * 0.9), int(before.height * 0.9)))
    _save(reused, out / "after_reused.jpg", lat, lon, now - timedelta(minutes=10))

    _save(_scene(2), out / "after_elsewhere.jpg", lat + 0.018, lon, now - timedelta(minutes=10))
    print(f"Wrote 4 photos to {out.resolve()}")


if __name__ == "__main__":
    main()
