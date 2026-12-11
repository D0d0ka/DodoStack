"""Local-file FFmpeg conversion shared by DodoTV and the standalone converter."""
import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Thread
import time


class ConversionError(Exception):
    def __init__(self, message, code='conversion_failed'):
        super().__init__(message)
        self.code = code


def binary(name):
    return shutil.which(name) or next((p for p in (f'/opt/homebrew/bin/{name}', f'/usr/local/bin/{name}')
                                     if Path(p).is_file()), name)


def inspect_video(path, ffprobe='ffprobe', timeout=180):
    try:
        result = subprocess.run([ffprobe, '-v', 'error', '-show_format', '-show_streams',
                                 '-of', 'json', str(path)], capture_output=True, timeout=timeout)
        if result.returncode:
            raise ConversionError('FFprobe could not read this video.', 'invalid_media')
        data = json.loads(result.stdout)
        streams = data.get('streams', [])
        video = next((s for s in streams if s.get('codec_type') == 'video'
                      and not s.get('disposition', {}).get('attached_pic')), None)
        audio = next((s for s in streams if s.get('codec_type') == 'audio'), {})
        if video is None:
            raise ConversionError('The file does not contain a video stream.', 'invalid_media')
        duration = float(data.get('format', {}).get('duration') or video.get('duration') or 0)
        if not math.isfinite(duration) or duration <= 0:
            raise ConversionError('The video has no readable duration.', 'invalid_media')
        return dict(duration=duration, codec=video.get('codec_name', ''),
                    audio_codec=audio.get('codec_name', ''), pixel_format=video.get('pix_fmt', ''),
                    video_index=int(video.get('index', 0)))
    except subprocess.TimeoutExpired:
        raise ConversionError('Video analysis timed out.', 'probe_timeout') from None
    except OSError:
        raise ConversionError('FFprobe could not start. Install FFmpeg and FFprobe.', 'probe_unavailable') from None
    except (ValueError, TypeError, KeyError):
        raise ConversionError('FFprobe returned invalid video metadata.', 'invalid_media') from None


def execute_ffmpeg(command, duration, *, timeout=7200, progress=None):
    """Drain progress continuously; bound diagnostics and reap children on every exit."""
    started = time.monotonic()
    command = [*command[:-1], '-progress', 'pipe:1', '-stats_period', '0.5', '-nostats', command[-1]]
    with TemporaryFile() as diagnostics:
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=diagnostics)
        except OSError:
            raise ConversionError('FFmpeg could not start. Check its installation.', 'conversion_unavailable') from None

        def read_progress():
            fields = {}
            for raw in process.stdout:
                key, separator, value = raw.decode('utf-8', 'replace').strip().partition('=')
                if not separator:
                    continue
                if key != 'progress':
                    # Ignore unrecognized keys rather than accumulating arbitrary diagnostics.
                    if key in {'out_time_us', 'out_time_ms', 'speed'}:
                        fields[key] = value
                    continue
                try:
                    seconds = max(0, float(fields.get('out_time_us', fields.get('out_time_ms', 0))) / 1e6)
                    speed = max(0, float(fields.get('speed', '0').rstrip('x')))
                    if not math.isfinite(seconds) or not math.isfinite(speed):
                        continue
                    if progress:
                        progress('converting', percent=min(99, seconds / duration * 100),
                                 processed_seconds=min(duration, seconds), duration_seconds=duration,
                                 speed=speed, eta_seconds=max(0, (duration - seconds) / speed) if speed else None,
                                 elapsed_seconds=time.monotonic() - started)
                except (ValueError, ZeroDivisionError):
                    continue

        reader = Thread(target=read_progress, daemon=True)
        reader.start()
        try:
            try:
                code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                raise ConversionError('Video conversion timed out. Increase VIDEO_CONVERSION_TIMEOUT if needed.',
                                      'conversion_timeout') from None
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            reader.join()
            process.stdout.close()
        if code:
            diagnostics.seek(0, os.SEEK_END)
            diagnostics.seek(max(0, diagnostics.tell() - 65536))
            tail = diagnostics.read()
            code_name = 'conversion_resources' if code in {-9, 137} else 'conversion_failed'
            if b'No space left on device' in tail:
                code_name = 'disk_full'
            raise ConversionError('FFmpeg could not convert this video.', code_name)


def convert_video(source, output, info, *, ffmpeg='ffmpeg', threads=2, timeout=7200, progress=None):
    """Convert the main video and first audio track to browser-compatible MP4."""
    copy_video = info['codec'] == 'h264' and info.get('pixel_format') == 'yuv420p'
    threads = max(1, min(32, int(threads)))
    command = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin',
               '-threads', str(threads), '-filter_threads', str(threads), '-i', str(source),
               '-map', f'0:{info.get("video_index", 0)}', '-map', '0:a:0?', '-sn', '-dn',
               '-c:v', 'copy' if copy_video else 'libx264']
    if not copy_video:
        command.extend(['-preset', 'fast', '-crf', '20', '-pix_fmt', 'yuv420p',
                        '-vf', 'scale=trunc(iw/2)*2:trunc(ih/2)*2'])
    command.extend(['-threads', str(threads), '-c:a', 'aac', '-b:a', '192k', '-ac', '2',
                    '-movflags', '+faststart', '-y', str(output)])
    if progress:
        progress('converting', percent=0, duration_seconds=info['duration'])
    execute_ffmpeg(command, info['duration'], timeout=timeout, progress=progress)


def validate_conversion(source_info, output_info):
    if output_info['codec'] != 'h264' or output_info['pixel_format'] != 'yuv420p' or (
            source_info['audio_codec'] and output_info['audio_codec'] != 'aac'):
        raise ConversionError('Converted file did not pass playback validation.')
    if abs(output_info['duration'] - source_info['duration']) > max(1, source_info['duration'] * .01):
        raise ConversionError('Converted video duration does not match the source.')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Convert a local video (including MKV) to DodoTV-compatible H.264/AAC MP4.')
    parser.add_argument('video', type=Path)
    parser.add_argument('-o', '--output', type=Path, help='Default: INPUT-converted.mp4; existing files are never overwritten.')
    parser.add_argument('--threads', type=int, default=2)
    parser.add_argument('--timeout', type=float, default=7200, help='Maximum conversion time in seconds.')
    args = parser.parse_args(argv)
    source = args.video.absolute()
    output = (args.output or source.with_name(source.stem + '-converted.mp4')).absolute()
    if not source.is_file():
        parser.error('Input must be an existing local video file.')
    if output.suffix.lower() != '.mp4' or output.exists() or output.is_symlink() or output == source:
        parser.error('Output must be a new .mp4 file, different from the input.')
    if args.threads < 1 or not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error('Threads and timeout must be positive.')
    # This utility deliberately has no application/database imports.
    last = [0.0]
    terminal = sys.stderr.isatty()
    started = time.monotonic()

    def progress(stage, **values):
        now = time.monotonic()
        if stage == 'converting' and values.get('percent', 0) > 0 and now - last[0] < (0.2 if terminal else 2):
            return
        last[0] = now
        percent = values.get('percent')
        if percent is None:
            text = f'{stage.capitalize()}… | {now - started:.0f}s'
        else:
            filled = int(percent / 5)
            text = f'Converting [{"#" * filled}{"-" * (20 - filled)}] {percent:.1f}% | {now - started:.0f}s'
            if values.get('speed'):
                text += f' | {values["speed"]:.1f}x | ~{values["eta_seconds"]:.0f}s remaining'
        print(('\r\033[2K' if terminal else '') + text, end='' if terminal else '\n', file=sys.stderr, flush=True)

    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        progress('probing')
        ffprobe = binary(os.environ.get('FFPROBE_BINARY', 'ffprobe'))
        info = inspect_video(source, ffprobe)
        with TemporaryDirectory(prefix='.dodotv-converter-', dir=output.parent) as folder:
            staged = Path(folder) / 'converted.mp4'
            convert_video(source, staged, info, ffmpeg=binary(os.environ.get('FFMPEG_BINARY', 'ffmpeg')),
                          threads=args.threads, timeout=args.timeout, progress=progress)
            progress('verifying')
            checked = inspect_video(staged, ffprobe)
            validate_conversion(info, checked)
            # Atomic publication without replacing a file created since the initial check.
            os.link(staged, output)
        print('\nDone (100%): ' + str(output), file=sys.stderr)
        return 0
    except KeyboardInterrupt:
        print('\nConversion interrupted. The original video is unchanged.', file=sys.stderr)
        return 130
    except (ConversionError, OSError) as exc:
        message = str(exc) if isinstance(exc, ConversionError) else 'Could not read or write the video files. Check paths and free disk space.'
        print('\nConversion failed: ' + message, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
