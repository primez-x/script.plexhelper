"""Pillow transforms for Kodi artwork. Cache names contain no source URLs."""
import hashlib
import io
import os
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageFilter

LIMIT = 192
MAX_BYTES = 128 * 1024 * 1024


def render(folder, source, image, mode, size=480, radius=60):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(repr((source, mode, size, radius)).encode()).hexdigest()
    target = folder / (digest + (".png" if mode == "crop" else ".jpg"))
    if target.exists():
        target.touch()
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
    temp = target.with_suffix(".tmp")
    try:
        image.save(temp, format="PNG" if mode == "crop" else "JPEG", quality=95)
        os.replace(temp, target)
    finally:
        if temp.exists():
            temp.unlink()
    total = 0
    for index, path in enumerate(sorted(folder.iterdir(), key=lambda f: f.stat().st_mtime_ns, reverse=True)):
        total += path.stat().st_size
        if index >= LIMIT or total > MAX_BYTES:
            path.unlink()
    return str(target)
