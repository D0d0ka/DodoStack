"""Bounded local uploads; re-encode artwork and audio before publishing files."""
from contextlib import contextmanager
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import uuid
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_BYTES = 256 * 1024 * 1024
MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_LYRICS_BYTES = 256 * 1024
MAX_DURATION = 6 * 3600
MEDIA_PATTERN = re.compile(r'(?:audio/[a-f0-9]{32}\.m4a|covers/[a-f0-9]{32}\.jpg)')
AUDIO_EXTENSIONS = {'.mp3', '.m4a', '.mp4', '.aac', '.wav', '.flac', '.ogg', '.opus', '.webm'}
DEMUXERS = {'.mp3': 'mp3', '.m4a': 'mov', '.mp4': 'mov', '.aac': 'aac',
            '.wav': 'wav', '.flac': 'flac', '.ogg': 'ogg', '.opus': 'ogg', '.webm': 'matroska'}


class MediaError(Exception):
    def __init__(self, code='invalid_audio'):
        self.code = code
        super().__init__(code)


MESSAGES = {
    'invalid_folder': 'Choose one folder with 1–200 audio files (up to 256 MiB total and 500 files including other formats). Other file formats are skipped.',
    'invalid_lyrics': 'Choose a UTF-8 TXT file or enter plain text lyrics (up to 256 KiB).',
    'invalid_audio': 'Could not read the audio file. Choose a valid MP3, M4A, AAC, WAV, FLAC, OGG, OPUS or WebM file.',
    'invalid_cover': 'Choose a valid JPG, PNG or WebP cover image (up to 12 MiB and 25 megapixels).',
    'too_large': 'Audio files can be up to 256 MiB and six hours long.',
    'tools_missing': 'Audio processing requires FFmpeg and FFprobe on the server.',
    'conversion_failed': 'Audio conversion failed. Try another file.',
    'timeout': 'Processing timed out. Try a shorter file or try again later.',
    'download_failed': 'YouTube import failed. Check that the track is available and try again.',
    'invalid_url': 'Enter a YouTube Music or YouTube watch link for a single track.',
    'duplicate': 'This YouTube track has already been imported.',
    'permission': 'The account that requested this import no longer has the Dodo Music admin permission.',
    'storage': 'Could not save the file. Check the available server storage and try again.',
}


def message(code):
    return MESSAGES.get(code, MESSAGES['storage'])


def read_lyrics(stream, filename):
    if Path(filename).suffix.lower() != '.txt':
        raise MediaError('invalid_lyrics')
    payload = stream.read(MAX_LYRICS_BYTES + 1)
    if len(payload) > MAX_LYRICS_BYTES:
        raise MediaError('invalid_lyrics')
    try:
        text = payload.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise MediaError('invalid_lyrics') from None
    if not text.strip():
        raise MediaError('invalid_lyrics')
    return validate_lyrics(text)


def validate_lyrics(text):
    if len(text.encode('utf-8')) > MAX_LYRICS_BYTES:
        raise MediaError('invalid_lyrics')
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if any((ord(char) < 32 and char not in '\n\t') or ord(char) == 127 for char in text):
        raise MediaError('invalid_lyrics')
    return text


def media_path(root, relative):
    if not relative or not MEDIA_PATTERN.fullmatch(relative):
        raise MediaError('storage')
    root = Path(root).absolute()
    candidate = root / relative
    if any(p.is_symlink() for p in (candidate, *candidate.parents)):
        raise MediaError('storage')
    return candidate


@contextmanager
def staging(root):
    folder = Path(root) / 'temp'
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='music-', dir=folder) as directory:
        yield Path(directory)


def copy_limited(source, destination, maximum):
    total = 0
    with Path(destination).open('xb') as target:
        while chunk := source.read(1024 * 1024):
            total += len(chunk)
            if total > maximum:
                raise MediaError('too_large')
            target.write(chunk)
    if not total:
        raise MediaError('invalid_audio')


def save_cover(stream, root, created):
    with staging(root) as folder:
        path = folder / 'image'
        try:
            copy_limited(stream, path, MAX_IMAGE_BYTES)
            with warnings.catch_warnings():
                warnings.simplefilter('error', Image.DecompressionBombWarning)
                with Image.open(path) as image:
                    if image.format not in {'JPEG', 'PNG', 'WEBP'} or image.width * image.height > 25_000_000:
                        raise MediaError('invalid_cover')
                    image = ImageOps.exif_transpose(image)
                    image.thumbnail((1600, 1600))
                    background = Image.new('RGB', image.size, '#16131b')
                    if 'A' in image.getbands():
                        background.paste(image, mask=image.getchannel('A'))
                    else:
                        background.paste(image.convert('RGB'))
                    relative = f'covers/{uuid.uuid4().hex}.jpg'
                    output = media_path(root, relative)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    created.append(relative)
                    background.save(output, 'JPEG', quality=88)
                    return relative
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError,
                Image.DecompressionBombWarning, MediaError):
            raise MediaError('invalid_cover') from None


def run_tool(command, timeout):
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=timeout)
    except FileNotFoundError:
        raise MediaError('tools_missing') from None
    except subprocess.TimeoutExpired:
        raise MediaError('timeout') from None
    if result.returncode:
        raise MediaError('conversion_failed')
    return result.stdout


def save_audio(source, root, created):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        raise MediaError('tools_missing')
    if source.stat().st_size > MAX_BYTES:
        raise MediaError('too_large')
    demuxer = DEMUXERS.get(source.suffix.lower())
    if not demuxer:
        raise MediaError('invalid_audio')
    try:
        probe = json.loads(run_tool(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe',
            '-f', demuxer, '-show_entries', 'format=duration:stream=codec_type', '-of', 'json', str(source)], 30))
        duration = float(probe.get('format', {}).get('duration', 0))
    except (ValueError, TypeError):
        raise MediaError('invalid_audio') from None
    if not any(s.get('codec_type') == 'audio' for s in probe.get('streams', [])) or not math.isfinite(duration) or duration <= 0:
        raise MediaError('invalid_audio')
    if duration > MAX_DURATION:
        raise MediaError('too_large')
    relative = f'audio/{uuid.uuid4().hex}.m4a'
    output = media_path(root, relative)
    output.parent.mkdir(parents=True, exist_ok=True)
    created.append(relative)
    run_tool(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-threads', '2',
        '-protocol_whitelist', 'file,pipe', '-f', demuxer, '-i', str(source), '-map', '0:a:0', '-vn',
        '-map_metadata', '-1', '-c:a', 'aac', '-b:a', '256k', '-threads', '2',
        '-movflags', '+faststart', '-fs', str(MAX_BYTES + 1024 * 1024), str(output)], 900)
    if output.stat().st_size > MAX_BYTES:
        raise MediaError('too_large')
    return relative, duration


def discard(root, files):
    for relative in files:
        try:
            media_path(root, relative).unlink(missing_ok=True)
        except (OSError, MediaError):
            pass  # Offline cleanup collects older unreferenced files.
