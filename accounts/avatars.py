"""Profile pictures: validated, cropped to a square, resized and re-encoded.

Re-encoding with Pillow means only pixels are kept: metadata (GPS location), embedded scripts and anything
else hidden in the uploaded file are dropped.
"""
from io import BytesIO

from django.core.files.base import ContentFile
from django.forms import ValidationError
from django.utils.translation import gettext as _
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 40_000_000          # refuse "decompression bombs" (tiny files that expand to huge images)
SIZE = 256
ALLOWED_FORMATS = {"PNG", "JPEG", "GIF", "WEBP"}
ACCEPT = "image/png,image/jpeg,image/gif,image/webp"


def process_avatar(uploaded):
    if uploaded.size > MAX_UPLOAD_BYTES:
        raise ValidationError(_("The picture is too large: the limit is 5 MB."))
    try:
        uploaded.seek(0)
        with Image.open(uploaded) as probe:
            fmt = probe.format
            width, height = probe.size
            probe.verify()
        if fmt not in ALLOWED_FORMATS:
            raise ValidationError(_("Use a PNG, JPEG, GIF or WebP picture."))
        if width * height > MAX_PIXELS:
            raise ValidationError(_("The picture has too many pixels."))
        uploaded.seek(0)
        with Image.open(uploaded) as img:
            img.seek(0)  # first frame of an animated GIF / WebP
            img = ImageOps.exif_transpose(img)
            img = img.convert("RGBA") if img.mode in ("RGBA", "LA", "P") else img.convert("RGB")
            img = ImageOps.fit(img, (SIZE, SIZE), Image.Resampling.LANCZOS)
            out = BytesIO()
            img.save(out, "WEBP", quality=85, method=4)
    except ValidationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ValidationError(_("This file isn't a picture the hub can read. Use PNG, JPEG, GIF or WebP."))
    return ContentFile(out.getvalue(), name="avatar.webp")
