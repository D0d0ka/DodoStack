"""Standalone conversion checks with generated local videos; no application stores."""
import array
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from builtin.DodoTV.video_conversion import ConversionError, convert_video, execute_ffmpeg, inspect_video, main

BASE = Path(__file__).resolve().parents[1] / 'builtin' / 'DodoTV'


class ConverterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg, cls.ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
        if not cls.ffmpeg or not cls.ffprobe:
            raise unittest.SkipTest('FFmpeg and FFprobe required')
        cls.temp = tempfile.TemporaryDirectory(prefix='dodotv-converter-tests-')
        cls.root = Path(cls.temp.name)
        cls.sources = []
        for extension, video, audio in [('mkv', 'mpeg4', 'ac3'), ('avi', 'mpeg4', 'pcm_s16le'),
                                         ('mov', 'mpeg4', 'aac'), ('webm', 'libvpx-vp9', 'libopus'),
                                         ('ts', 'mpeg2video', 'mp2')]:
            path = cls.root / ('sample.' + extension)
            subprocess.run([cls.ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=160x120:d=1',
                            '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-threads', '2',
                            '-c:v', video, '-c:a', audio, '-shortest', str(path)], check=True)
            cls.sources.append(path)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_common_formats_convert_with_real_progress_and_audible_audio(self):
        for source in self.sources:
            with self.subTest(source=source.suffix):
                output = source.with_name('converted-' + source.suffix[1:] + '.mp4')
                events = []
                info = inspect_video(source, self.ffprobe)
                convert_video(source, output, info, ffmpeg=self.ffmpeg,
                              progress=lambda stage, **values: events.append((stage, values)))
                checked = inspect_video(output, self.ffprobe)
                self.assertEqual(checked['codec'], 'h264')
                self.assertEqual(checked['audio_codec'], 'aac')
                self.assertEqual(checked['pixel_format'], 'yuv420p')
                self.assertTrue(any(v.get('processed_seconds', 0) > 0 for _, v in events))
                self.assertTrue(all(0 <= v['percent'] <= 99 for _, v in events))
                decoded = subprocess.run([self.ffmpeg, '-v', 'error', '-i', str(output), '-vn',
                                          '-f', 's16le', '-ac', '1', 'pipe:1'], capture_output=True, check=True).stdout
                self.assertGreater(max(map(abs, array.array('h', decoded))), 100)

    def test_exact_converter_command_preserves_source_and_never_overwrites(self):
        source = self.sources[0]
        before = source.read_bytes()
        result = subprocess.run([sys.executable, str(BASE / 'converter'), str(source)],
                                cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('100%', result.stderr)
        output = source.with_name('sample-converted.mp4')
        self.assertTrue(output.exists())
        converted = output.read_bytes()
        result = subprocess.run([sys.executable, str(BASE / 'converter'), str(source)], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(output.read_bytes(), converted)
        self.assertFalse(list(self.root.glob('.dodotv-converter-*')))
        self.assertFalse(list(self.root.rglob('*.db')))
        self.assertFalse(list(self.root.rglob('*.sqlite3')))

    def test_bad_input_and_conversion_failure_leave_no_output_or_staging(self):
        source = self.root / 'broken.mkv'
        source.write_bytes(b'broken')
        output = self.root / 'broken-output.mp4'
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main([str(source), '-o', str(output)]), 1)
            def failure(_source, target, *args, **kwargs):
                target.write_bytes(b'partial')
                raise ConversionError('failed')
            with patch('builtin.DodoTV.video_conversion.convert_video', side_effect=failure):
                self.assertEqual(main([str(self.sources[0]), '-o', str(output)]), 1)
            def interrupted(_source, target, *args, **kwargs):
                target.write_bytes(b'partial')
                raise KeyboardInterrupt
            with patch('builtin.DodoTV.video_conversion.convert_video', side_effect=interrupted):
                self.assertEqual(main([str(self.sources[0]), '-o', str(output)]), 130)
        self.assertFalse(output.exists())
        self.assertFalse(list(self.root.glob('.dodotv-converter-*')))

    def test_silent_odd_sized_video_becomes_even_sized_h264_without_audio(self):
        source = self.root / 'odd.mkv'
        output = self.root / 'odd-converted.mp4'
        subprocess.run([self.ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=161x121:duration=1',
                        '-threads', '2', '-c:v', 'ffv1', str(source)], check=True)
        convert_video(source, output, inspect_video(source, self.ffprobe), ffmpeg=self.ffmpeg)
        checked = inspect_video(output, self.ffprobe)
        self.assertEqual(checked['codec'], 'h264')
        self.assertEqual(checked['audio_codec'], '')

    def test_timeout_and_failure_are_classified_and_process_is_reaped(self):
        # A local executable exercises the real pipe reader and process timeout.
        tool = self.root / 'fake_ffmpeg'
        tool.write_text(f'#!{sys.executable}\nimport time\ntime.sleep(30)\n')
        tool.chmod(0o700)
        with self.assertRaises(ConversionError) as error:
            execute_ffmpeg([str(tool), 'unused.mp4'], 1, timeout=.1)
        self.assertEqual(error.exception.code, 'conversion_timeout')
        tool.write_text(f'#!{sys.executable}\nimport sys\nprint("No space left on device: private details", file=sys.stderr)\nsys.exit(1)\n')
        with self.assertRaises(ConversionError) as error:
            execute_ffmpeg([str(tool), 'unused.mp4'], 1, timeout=1)
        self.assertEqual(error.exception.code, 'disk_full')
        self.assertNotIn('private', str(error.exception))


if __name__ == '__main__':
    unittest.main()
