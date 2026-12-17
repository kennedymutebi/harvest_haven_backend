"""Safe profile photo upload validation and Pillow processing.

Enforces:
- Max upload size: 5 MB
- Rejects SVG (by content-type, extension, or XML/SVG signature) and non-images
- Pillow decode & verification (with decompression-bomb protection)
- EXIF orientation transpose + full EXIF/metadata stripping
- Resize to max 512x512 preserving aspect ratio
- Re-encode as WebP (or JPEG fallback) at quality 80
- Random UUID4 filename stored under MEDIA_ROOT/profile_pictures/
"""

from __future__ import annotations

import io
import os
from typing import Tuple
import uuid

from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError, features

MAX_AVATAR_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_AVATAR_DIMENSION = 512
AVATAR_QUALITY = 80
MAX_AVATAR_PIXELS = 25_000_000

_ALLOWED_RASTER_FORMATS = frozenset({'JPEG', 'PNG', 'WEBP', 'GIF', 'BMP', 'TIFF', 'MPO'})
_SVG_SIGNATURES = (b'<svg', b'<?xml', b'<!doctype svg')


class InvalidAvatarUploadError(Exception):
    """Raised when an uploaded profile photo fails size, type, or Pillow validation."""


def _looks_like_svg(raw: bytes, filename: str, content_type: str) -> bool:
    ext = os.path.splitext(filename or '')[1].lower()
    if ext in ('.svg', '.svgz'):
        return True
    if 'svg' in (content_type or '').lower():
        return True
    head = raw[:512].lstrip().lower()
    return any(sig in head for sig in _SVG_SIGNATURES)


def process_avatar_upload(uploaded_file) -> Tuple[str, ContentFile]:
    """Validate, strip EXIF, resize (<=512px), and re-encode an uploaded image.

    Returns `(random_filename, ContentFile)` ready to save to `ImageField`.
    """
    if uploaded_file is None:
        raise InvalidAvatarUploadError('No image file provided.')

    declared_size = getattr(uploaded_file, 'size', None)
    if declared_size is not None:
        if declared_size <= 0:
            raise InvalidAvatarUploadError('Uploaded file is empty.')
        if declared_size > MAX_AVATAR_BYTES:
            raise InvalidAvatarUploadError('Profile photo must be 5 MB or smaller.')

    try:
        uploaded_file.seek(0)
    except Exception:
        pass

    raw = uploaded_file.read(MAX_AVATAR_BYTES + 1)
    if not raw:
        raise InvalidAvatarUploadError('Uploaded file is empty.')
    if len(raw) > MAX_AVATAR_BYTES:
        raise InvalidAvatarUploadError('Profile photo must be 5 MB or smaller.')

    filename = getattr(uploaded_file, 'name', '') or ''
    content_type = getattr(uploaded_file, 'content_type', '') or ''
    if _looks_like_svg(raw, filename, content_type):
        raise InvalidAvatarUploadError('SVG files are not allowed. Upload a JPEG, PNG, or WebP photo.')

    prev_max_pixels = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_AVATAR_PIXELS
    try:
        # 1. Verify image integrity first
        try:
            with Image.open(io.BytesIO(raw)) as probe:
                fmt = (probe.format or '').upper()
                probe.verify()
        except Image.DecompressionBombError as exc:
            raise InvalidAvatarUploadError('Image resolution is too large.') from exc
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise InvalidAvatarUploadError('Uploaded file is not a valid image.') from exc

        if fmt not in _ALLOWED_RASTER_FORMATS:
            raise InvalidAvatarUploadError(
                'Unsupported image format. Please upload a JPEG, PNG, or WebP photo.'
            )

        # 2. Reopen, apply EXIF orientation, strip all metadata, and resize <= 512px
        try:
            with Image.open(io.BytesIO(raw)) as img:
                img.load()
                img = ImageOps.exif_transpose(img)

                if img.mode in ('RGBA', 'LA') or (
                    img.mode == 'P' and 'transparency' in img.info
                ):
                    rgba = img.convert('RGBA')
                    canvas = Image.new('RGB', rgba.size, (255, 255, 255))
                    canvas.paste(rgba, mask=rgba.getchannel('A'))
                    rgb = canvas
                else:
                    rgb = img.convert('RGB')

                # Fresh image copy strips all EXIF, ICC, XMP, and text chunks.
                clean = Image.new('RGB', rgb.size)
                clean.paste(rgb)
                clean.thumbnail(
                    (MAX_AVATAR_DIMENSION, MAX_AVATAR_DIMENSION),
                    Image.Resampling.LANCZOS,
                )

                out = io.BytesIO()
                if features.check('webp'):
                    clean.save(out, format='WEBP', quality=AVATAR_QUALITY, method=4)
                    ext = 'webp'
                else:
                    clean.save(
                        out,
                        format='JPEG',
                        quality=AVATAR_QUALITY,
                        optimize=True,
                    )
                    ext = 'jpg'
        except Image.DecompressionBombError as exc:
            raise InvalidAvatarUploadError('Image resolution is too large.') from exc
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise InvalidAvatarUploadError('Could not process uploaded image.') from exc
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max_pixels

    random_name = f'{uuid.uuid4().hex}.{ext}'
    return random_name, ContentFile(out.getvalue(), name=random_name)
