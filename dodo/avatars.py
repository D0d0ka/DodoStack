"""Bounded shared account pictures, served only to the current account."""
import base64
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from .framework import Response

MAX_BYTES = 800_000
EMPTY_PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGNgAAIAAAUAAaX2RaAAAAAASUVORK5CYII=')


def normalize(data):
    if not data or len(data) > MAX_BYTES:
        raise ValueError('Choose a picture up to 800 KB.')
    try:
        with Image.open(BytesIO(data), formats=('JPEG', 'PNG', 'WEBP')) as image:
            if image.width * image.height > 4_000_000:
                raise ValueError('Choose a picture with at most 4 million pixels.')
            image.load()
            cropped = ImageOps.fit(ImageOps.exif_transpose(image).convert('RGBA'), (256, 256))
            # A fresh image discards EXIF, location and other uploaded metadata.
            clean = Image.new('RGB', (256, 256), 'white')
            clean.paste(cropped, mask=cropped.getchannel('A'))
            output = BytesIO()
            clean.save(output, format='PNG')
            return output.getvalue()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        raise ValueError('Choose a valid JPEG, PNG or WebP picture.') from None


def response(identity, request, user, *, service=None):
    headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}
    if request.method not in {'GET', 'HEAD'}:
        return Response(b'', 405, {**headers, 'Allow': 'GET, HEAD'})
    if not user:
        return Response(b'', 401, headers)
    if identity.account_destination(user) or (service and not identity.can_access_service(service, user)):
        return Response(b'', 403, headers)
    return Response(identity.accounts.avatar(user['id']) or EMPTY_PNG, 200,
                    {**headers, 'Content-Type': 'image/png'})
