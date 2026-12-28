"""Pillow transforms for Kodi artwork. Cache names contain no source URLs."""
import hashlib
import io
import os
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageDraw, ImageFilter, ImageOps

LIMIT = 384
CORNER = 40  # radius of the menu corners; the skin draws them with a border of 80
MAX_BYTES = 128 * 1024 * 1024


def _tiled(image):
    """The image top right and its mirror images around, so the colours run on across the page."""
    w, h = image.size
    page = Image.new("RGB", (2 * w, 2 * h))
    page.paste(image, (w, 0))
    page.paste(ImageOps.mirror(image), (0, 0))
    page.paste(ImageOps.flip(page.crop((0, 0, 2 * w, h))), (0, h))
    return page


def _rounded(image):
    w, h = image.size
    mask = Image.new("L", (4 * w, 4 * h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, 4 * w - 1, 4 * h - 1), 4 * CORNER, fill=255)
    image = image.convert("RGBA")
    image.putalpha(mask.resize((w, h), Image.Resampling.BOX))
    return image


def render(folder, source, image, mode, size=480, radius=60):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(repr((source, mode, size, radius)).encode()).hexdigest()
    target = folder / (digest + (".png" if mode == "crop" else ".jpg"))
    parts = [target] + ([Path(str(target) + end) for end in ("-tiled.jpg", "-rounded.png")] if mode == "blur" else [])
    if all(path.exists() for path in parts):
        for path in parts:
            path.touch()
        return str(target)
    if image is None:
        import xbmcvfs
        # Kodi's own copy: Plex drops the address when the artwork changes
        handle = xbmcvfs.File(source if source.startswith("image://") else "image://%s/" % quote(source, safe=""))
        try:
            content = handle.readBytes(24 * 1024 * 1024)
        finally:
            handle.close()
        image = Image.open(io.BytesIO(content))
    if image.width * image.height > 40000000:
        return ""
    if mode == "crop":
        image = image.convert("RGBA")
        bounds = image.getchannel("A").getbbox()
        if not bounds:
            return ""
        image = image.crop(bounds)
        image.thumbnail((2160, 1080), Image.Resampling.LANCZOS)
    else:
        image.draft("RGB", (size, size))
        image.thumbnail((size * 2, size), Image.Resampling.LANCZOS)
        image = image.convert("RGB").filter(ImageFilter.GaussianBlur(radius))
    images = [image] + ([_tiled(image), _rounded(image)] if mode == "blur" else [])
    # The plain image last: its presence tells that the others are complete
    for path, image in reversed(list(zip(parts, images))):
        temp = target.with_suffix(".tmp")
        try:
            image.save(temp, format="PNG" if path.suffix == ".png" else "JPEG", quality=95)
            os.replace(temp, path)
        finally:
            if temp.exists():
                temp.unlink()
    total = 0
    for index, path in enumerate(sorted(folder.iterdir(), key=lambda f: f.stat().st_mtime_ns, reverse=True)):
        total += path.stat().st_size
        if index >= LIMIT or total > MAX_BYTES:
            path.unlink()
    return str(target)
