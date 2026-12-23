"""Run library HTTP checks against a disposable installed service."""
import os
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from io import BytesIO
from unittest.mock import patch

from checks.workspace_fixture import copy_workspace
from checks import books_samples as samples
from builtin.dodobooks.processing import inspect_file
PARSERS = all(importlib.util.find_spec(name) for name in ('pypdf', 'striprtf', 'defusedxml', 'rarfile'))
if PARSERS:
    from builtin.dodobooks.reader import process


@unittest.skipUnless(PARSERS, 'Install builtin/dodobooks/requirements.txt for document reader checks')
class DocumentTests(unittest.TestCase):
    def parse(self, kind, data, action='inspect', section=0, resource=''):
        with tempfile.TemporaryDirectory(prefix='dodobooks-document-') as directory:
            path = Path(directory) / ('sample.' + kind)
            path.write_bytes(data)
            return process(path, kind, action, section, resource)

    def test_epub_metadata_chapters_and_sanitizing(self):
        info = self.parse('epub', samples.epub(), 'read')
        self.assertEqual(info['metadata']['title'], 'Detected EPUB title')
        self.assertEqual(info['metadata']['author'], 'Detected Author')
        self.assertEqual(info['metadata']['description'], 'Detected description')
        self.assertEqual(info['metadata']['publisher'], 'Fixture Press')
        self.assertTrue(info['has_cover'])
        self.assertEqual([chapter['title'] for chapter in info['chapters']], ['Opening', 'The ending'])
        self.assertIn('Hello, reader.', info['html'])
        self.assertIn('?section=1', info['html'])
        self.assertIn('data-book-image="OEBPS/images/cover.jpg"', info['html'])
        for unsafe in ('secretScript', 'tracker.invalid', 'javascript:', 'onerror', 'onload', '<script', '<form'):
            self.assertNotIn(unsafe, info['html'])
        self.assertIn('Second chapter', self.parse('epub', samples.epub(), 'read', 1)['html'])
        self.assertIn('image', self.parse('epub', samples.epub(), 'cover'))
        self.assertIn('error', self.parse('epub', samples.epub(), 'image', resource='OEBPS/book.opf'))

    def test_document_and_comic_formats(self):
        cases = [('docx', samples.docx(), 'Word paragraph', 'Office title'),
                 ('odt', samples.odt(), 'Open document text.', 'ODT title'),
                 ('fb2', samples.fb2(), 'FictionBook content.', 'FictionBook title'),
                 ('txt', 'Tere, lugeja!\n\n<script>plain text</script>'.encode('utf-16'), 'Tere, lugeja!', None),
                 ('rtf', br'{\rtf1\ansi{\info{\title RTF title}{\author RTF author}}Hello \b RTF\b0\par reader.}', 'Hello', 'RTF title'),
                 ('mobi', samples.kindle(), 'Kindle content.', 'Kindle title'),
                 ('azw', samples.kindle(2), 'Kindle content.', 'Kindle title'),
                 ('azw3', samples.kindle(2), 'Kindle content.', 'Kindle title')]
        for kind, data, text, title in cases:
            with self.subTest(kind=kind):
                result = self.parse(kind, data, 'read')
                self.assertTrue(result.get('readable'), result)
                self.assertIn(text, result['html'])
                if title:
                    self.assertEqual(result['metadata']['title'], title)
                if kind == 'txt':
                    self.assertIn('&lt;script&gt;', result['html'])
        for kind, data in [('cbz', samples.zipped({'10.jpg': samples.jpeg(), '2.jpg': samples.jpeg(),
                'ComicInfo.xml': '<ComicInfo><Title>Comic title</Title><Writer>Artist</Writer></ComicInfo>'})),
                           ('cbr', samples.cbr())]:
            with self.subTest(kind=kind):
                result = self.parse(kind, data, 'read')
                self.assertTrue(result.get('readable'), result)
                self.assertIn('data-book-image', result['html'])
                self.assertIn('image', self.parse(kind, data, 'cover'))

    def test_pdf_metadata_and_invalid_documents(self):
        from pypdf import PdfWriter
        output = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.add_metadata({'/Title': 'PDF title', '/Author': 'PDF Author', '/Subject': 'PDF description'})
        writer.write(output)
        result = self.parse('pdf', output.getvalue())
        self.assertEqual(result['metadata']['title'], 'PDF title')
        self.assertEqual(result['metadata']['pages'], '1')
        for kind, data in [('epub', b'not zip'), ('fb2', b'<!DOCTYPE x [<!ENTITY x SYSTEM "file:///etc/passwd">]><x>&x;</x>'),
                           ('epub', samples.zipped({'../outside': b'bad'})), ('mobi', b'not mobi')]:
            with self.subTest(kind=kind):
                self.assertIn('error', self.parse(kind, data))
        with patch('builtin.dodobooks.reader.MAX_XML', 20):
            self.assertEqual(self.parse('epub', samples.epub())['error'], 'limited')
        # A broken navigation document must not discard metadata already found.
        with zipfile.ZipFile(BytesIO(samples.epub())) as original:
            entries = {name: original.read(name) for name in original.namelist() if name != 'OEBPS/nav.xhtml'}
        result = self.parse('epub', samples.zipped(entries))
        self.assertIn('error', result)
        self.assertEqual(result['metadata']['title'], 'Detected EPUB title')

    def test_worker_and_failure_limits(self):
        with tempfile.TemporaryDirectory(prefix='dodobooks-worker-') as directory:
            path = Path(directory) / 'book.epub'
            path.write_bytes(samples.epub())
            self.assertEqual(inspect_file(path, 'epub')['metadata']['title'], 'Detected EPUB title')
            with patch('builtin.dodobooks.processing.subprocess.run', side_effect=subprocess.TimeoutExpired('fixture', 15)):
                self.assertEqual(inspect_file(path, 'epub'), {'error': 'unavailable'})


@unittest.skipUnless(PARSERS, 'Install builtin/dodobooks/requirements.txt for document reader checks')
class BooksTests(unittest.TestCase):
    def test_isolated_books_service(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-books-checks-') as directory:
            root = Path(directory)
            copy_workspace(repo, root, activate=False)
            for package in ('dodobooks', 'doodle'):
                shutil.copytree(repo / 'builtin' / package, root / 'services' / package,
                               ignore=shutil.ignore_patterns('instance', '__pycache__', '.env', '.env.*', '*.db'))
            env = {k: v for k, v in os.environ.items() if not k.startswith(('DODO_', '_DODO_'))
                   and k not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}
            env['DODO_SECRET_KEY'] = 'isolated-books-key'
            result = subprocess.run([sys.executable, '-c', (repo / 'checks/books_http_fixture.py').read_text()],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            print(result.stdout.strip())


if __name__ == '__main__':
    unittest.main()
