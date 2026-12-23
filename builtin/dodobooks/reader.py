"""Bounded document parsing. Uploaded markup is never served as active content."""
from base64 import b64decode, b64encode
from io import BytesIO
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
import html
import json
import posixpath
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile

from bs4 import BeautifulSoup
from defusedxml import ElementTree as ET
from PIL import Image, ImageOps

MAX_XML = 4 * 1024 * 1024
MAX_IMAGE = 8 * 1024 * 1024
MAX_TEXT = 4 * 1024 * 1024
MAX_SECTIONS = 2000


class DocumentError(Exception):
    pass


def clean(value, limit=4000):
    text = BeautifulSoup(str(value or '')[:limit * 4], 'html.parser').get_text(' ', strip=True)
    return ' '.join(text.replace('\x00', '').split())[:limit]


def local(tag):
    return tag.rsplit('}', 1)[-1]


def xml(data):
    if len(data) > MAX_XML:
        raise DocumentError('limited')
    return ET.fromstring(data)


def texts(root, name):
    return [' '.join(node.itertext()).strip() for node in root.iter() if local(node.tag) == name]


def first(root, name):
    return next(iter(texts(root, name)), '')


def text_html(value):
    return ''.join('<p>' + html.escape(part) + '</p>' for part in re.split(r'\n\s*\n', value) if part.strip())


def decode(data):
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        return data.decode('utf-16', errors='replace')
    try:
        return data.decode('utf-8-sig')
    except UnicodeError:
        return data.decode('cp1252', errors='replace')


def relative(base, target):
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or '\\' in target or '\x00' in target:
        return None
    path = posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(parsed.path)))
    if path.startswith(('/', '../')) or path == '..':
        return None
    return path


class Archive:
    def __init__(self, path):
        self.zip = zipfile.ZipFile(path)
        infos = self.zip.infolist()
        if len(infos) > 10000 or sum(item.file_size for item in infos) > 256 * 1024 * 1024:
            self.zip.close()
            raise DocumentError('limited')
        self.names = {}
        for item in infos:
            name = item.filename
            if (name in self.names or '\\' in name or '\x00' in name or name.startswith('/')
                    or '..' in PurePosixPath(name).parts or item.flag_bits & 1
                    or (item.external_attr >> 16) & 0o170000 == 0o120000):
                self.zip.close()
                raise DocumentError('invalid')
            self.names[name] = item

    def read(self, name, maximum=MAX_XML):
        item = self.names.get(name)
        if item is None or item.file_size > maximum or item.is_dir():
            raise DocumentError('limited' if item and item.file_size > maximum else 'invalid')
        with self.zip.open(item) as stream:
            data = stream.read(maximum + 1)
        if len(data) > maximum:
            raise DocumentError('limited')
        return data

    def close(self):
        self.zip.close()


class RarArchive:
    def __init__(self, path):
        import rarfile
        self.zip = rarfile.RarFile(path)
        infos = self.zip.infolist()
        if self.zip.needs_password():
            self.zip.close()
            raise DocumentError('protected')
        if len(infos) > 10000 or sum(item.file_size for item in infos) > 256 * 1024 * 1024:
            self.zip.close()
            raise DocumentError('limited')
        self.names = {}
        for item in infos:
            name = item.filename
            if (name in self.names or '\\' in name or '\x00' in name or name.startswith('/')
                    or '..' in PurePosixPath(name).parts or item.is_symlink()):
                self.zip.close()
                raise DocumentError('invalid')
            self.names[name] = item

    def read(self, name, maximum=MAX_XML):
        import rarfile
        item = self.names.get(name)
        if item is None or item.file_size > maximum or not item.is_file():
            raise DocumentError('invalid')
        try:
            with self.zip.open(item) as stream:
                data = stream.read(maximum + 1)
        except rarfile.RarCannotExec:
            raise DocumentError('legacy') from None
        if len(data) > maximum:
            raise DocumentError('limited')
        return data

    def close(self):
        self.zip.close()


def sanitize(source, base, chapters, images):
    soup = BeautifulSoup(source, 'html.parser')
    for node in soup(['script', 'style', 'iframe', 'object', 'embed', 'svg', 'math',
                      'form', 'input', 'button', 'textarea', 'select', 'link', 'meta', 'base']):
        node.decompose()
    root = soup.body or soup
    allowed = {'p', 'div', 'span', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote',
               'pre', 'code', 'em', 'strong', 'b', 'i', 'u', 's', 'sub', 'sup', 'br',
               'hr', 'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'table', 'thead', 'tbody',
               'tr', 'th', 'td', 'caption', 'a', 'img', 'figure', 'figcaption', 'section'}
    targets = {entry['key']: index for index, entry in enumerate(chapters)}
    for node in list(root.find_all(True)):
        if node.name not in allowed:
            node.unwrap()
            continue
        attrs = {}
        if node.name == 'a':
            href = str(node.get('href', ''))
            target = relative(base, href)
            if target in targets:
                attrs['href'] = '?section=' + str(targets[target])
                fragment = re.sub(r'[^\w-]', '', urlsplit(href).fragment)[:100]
                if fragment:
                    attrs['href'] += '#' + fragment
            elif href.startswith('#'):
                attrs['href'] = '#' + re.sub(r'[^\w-]', '', href[1:])[:100]
            elif urlsplit(href).scheme in {'http', 'https'}:
                attrs.update(href=href, rel='noopener noreferrer', target='_blank')
        elif node.name == 'img':
            target = relative(base, str(node.get('src', '')))
            if target not in images:
                node.decompose()
                continue
            # Route replaces these generated attributes with authorized local URLs.
            attrs = {'data-book-image': target, 'alt': clean(node.get('alt', ''), 200), 'loading': 'lazy'}
        if node.get('id'):
            attrs['id'] = re.sub(r'[^\w-]', '', str(node['id']))[:100]
        node.attrs = attrs
    return root.decode_contents()[:MAX_TEXT]


class Document:
    def __init__(self, path, kind):
        self.path, self.kind = Path(path), kind
        self.archive = None
        self.meta = {}
        self.chapters = []
        self.images = set()
        self.cover = ''
        self.body = ''
        self.fb2 = None
        if kind in {'epub', 'docx', 'odt', 'cbz'}:
            self.archive = Archive(path)
        if kind == 'cbr':
            self.archive = RarArchive(path)
        if kind == 'epub':
            self.epub()
        elif kind in {'docx', 'odt'}:
            self.office()
        elif kind == 'fb2':
            self.fictionbook()
        elif kind in {'cbz', 'cbr'}:
            self.comic()
        elif kind in {'txt', 'rtf'}:
            data = self.read_file(MAX_TEXT)
            if kind == 'rtf':
                from striprtf.striprtf import rtf_to_text
                raw = data.decode('cp1252', errors='replace')
                for name, tag in [('title', 'title'), ('author', 'author'), ('description', 'subject')]:
                    match = re.search(r'\{\\' + tag + r'\s+([^{}]*)\}', raw)
                    if match:
                        self.meta[name] = rtf_to_text(match[1], errors='replace')
                text = rtf_to_text(raw, errors='replace')
            else:
                text = decode(data)
            self.text_sections(text)
        elif kind in {'mobi', 'azw', 'azw3'}:
            self.kindle()
        elif kind == 'pdf':
            self.pdf()
        elif kind in {'doc', 'djvu'}:
            tool = shutil.which('antiword' if kind == 'doc' else 'djvutxt')
            if not tool:
                raise DocumentError('legacy')
            with tempfile.TemporaryFile() as output:
                subprocess.run([tool, str(self.path)], stdin=subprocess.DEVNULL, stdout=output,
                               stderr=subprocess.DEVNULL, timeout=10, check=True)
                if output.tell() > MAX_TEXT:
                    raise DocumentError('limited')
                output.seek(0)
                self.text_sections(decode(output.read(MAX_TEXT + 1)))
        else:
            raise DocumentError('legacy')
        self.meta = {key: clean(value, 4000 if key == 'description' else 500)
                     for key, value in self.meta.items() if value}
        if len(self.chapters) > MAX_SECTIONS:
            raise DocumentError('limited')

    def read_file(self, maximum):
        if self.path.stat().st_size > maximum:
            raise DocumentError('limited')
        return self.path.read_bytes()

    def close(self):
        if self.archive:
            self.archive.close()

    def epub(self):
        archive = self.archive
        container = xml(archive.read('META-INF/container.xml'))
        package = next((node.get('full-path') for node in container.iter() if local(node.tag) == 'rootfile'), None)
        root = xml(archive.read(package))
        metadata = next((node for node in root if local(node.tag) == 'metadata'), root)
        for field in ('title', 'description', 'language', 'publisher', 'date', 'identifier', 'subject'):
            self.meta[field] = '; '.join(texts(metadata, field))
        self.meta['author'] = ', '.join(texts(metadata, 'creator'))
        items = {node.get('id'): node for node in root.iter() if local(node.tag) == 'item'}
        for node in items.values():
            key = relative(package, node.get('href', ''))
            if node.get('media-type', '').startswith('image/') and key in archive.names:
                self.images.add(key)
                if 'cover-image' in node.get('properties', '').split():
                    self.cover = key
        if not self.cover:
            cover_id = next((node.get('content') for node in metadata.iter()
                             if local(node.tag) == 'meta' and node.get('name') == 'cover'), '')
            if cover_id in items:
                self.cover = relative(package, items[cover_id].get('href', '')) or ''
        labels = {}
        for item in items.values():
            if 'nav' in item.get('properties', '').split():
                nav_path = relative(package, item.get('href', ''))
                soup = BeautifulSoup(archive.read(nav_path), 'html.parser')
                for link in soup.find_all('a', href=True):
                    target = relative(nav_path, link['href'])
                    labels.setdefault(target, clean(link.get_text(' ', strip=True), 200))
            if item.get('media-type') == 'application/x-dtbncx+xml':
                nav_path = relative(package, item.get('href', ''))
                nav = xml(archive.read(nav_path))
                for point in nav.iter():
                    if local(point.tag) == 'navPoint':
                        content = next((n for n in point if local(n.tag) == 'content'), None)
                        if content is not None:
                            labels.setdefault(relative(nav_path, content.get('src', '')), first(point, 'text'))
        for ref in root.iter():
            if local(ref.tag) != 'itemref':
                continue
            item = items.get(ref.get('idref'))
            if item is None or item.get('media-type') not in {'application/xhtml+xml', 'text/html'}:
                continue
            key = relative(package, item.get('href', ''))
            if key not in archive.names:
                continue
            title = labels.get(key) or f'Chapter {len(self.chapters) + 1}'
            self.chapters.append({'key': key, 'title': clean(title, 200)})

    def office(self):
        archive = self.archive
        if self.kind == 'docx':
            if 'docProps/core.xml' in archive.names:
                root = xml(archive.read('docProps/core.xml'))
                for name, tag in [('title', 'title'), ('author', 'creator'), ('description', 'description'),
                                  ('language', 'language'), ('date', 'created'), ('subject', 'subject')]:
                    self.meta[name] = first(root, tag)
            root = xml(archive.read('word/document.xml'))
            paragraphs = [''.join(node.itertext()) for node in root.iter() if local(node.tag) == 'p']
        else:
            if 'meta.xml' in archive.names:
                root = xml(archive.read('meta.xml'))
                for name, tag in [('title', 'title'), ('author', 'initial-creator'), ('description', 'description'),
                                  ('language', 'language'), ('date', 'creation-date'), ('subject', 'subject')]:
                    self.meta[name] = first(root, tag)
            root = xml(archive.read('content.xml'))
            paragraphs = [''.join(node.itertext()) for node in root.iter() if local(node.tag) in {'p', 'h'}]
        self.text_sections('\n\n'.join(paragraphs))

    def fictionbook(self):
        self.fb2 = xml(self.read_file(MAX_XML))
        info = next((n for n in self.fb2.iter() if local(n.tag) == 'title-info'), self.fb2)
        self.meta.update(title=first(info, 'book-title'), description=first(info, 'annotation'),
                         language=first(info, 'lang'), date=first(info, 'date'), subject='; '.join(texts(info, 'genre')))
        self.meta['author'] = ', '.join(' '.join(filter(None, (first(n, 'first-name'), first(n, 'middle-name'), first(n, 'last-name'))))
                                       for n in info if local(n.tag) == 'author')
        self.meta['publisher'] = first(self.fb2, 'publisher')
        self.meta['identifier'] = first(self.fb2, 'isbn')
        for node in self.fb2.iter():
            if local(node.tag) == 'binary' and node.get('content-type', '').startswith('image/'):
                self.images.add('#' + node.get('id', ''))
        coverpage = next((n for n in info if local(n.tag) == 'coverpage'), None)
        if coverpage is not None:
            image = next((n for n in coverpage if local(n.tag) == 'image'), None)
            if image is not None:
                self.cover = next((v for k, v in image.attrib.items() if local(k) == 'href'), '')
        bodies = [n for n in self.fb2 if local(n.tag) == 'body']
        self.sections = []
        for body in bodies:
            sections = [n for n in body if local(n.tag) == 'section'] or [body]
            for section in sections:
                self.sections.append(section)
                self.chapters.append({'key': str(len(self.chapters)), 'title': clean(first(section, 'title') or f'Chapter {len(self.chapters)+1}', 200)})

    def comic(self):
        for name in sorted(self.archive.names, key=lambda value: [int(p) if p.isdigit() else p.lower() for p in re.split(r'(\d+)', value)]):
            if PurePosixPath(name).suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp', '.gif'}:
                self.images.add(name)
                self.chapters.append({'key': name, 'title': f'Page {len(self.chapters)+1}'})
        if self.chapters:
            self.cover = self.chapters[0]['key']
        if 'ComicInfo.xml' in self.archive.names:
            root = xml(self.archive.read('ComicInfo.xml'))
            self.meta.update(title=first(root, 'Title') or first(root, 'Series'), author=first(root, 'Writer'),
                             description=first(root, 'Summary'), language=first(root, 'LanguageISO'),
                             publisher=first(root, 'Publisher'), subject=first(root, 'Genre'), date=first(root, 'Year'))

    def text_sections(self, text):
        if len(text) > MAX_TEXT:
            raise DocumentError('limited')
        self.parts = []
        # Avoid cutting through paragraphs where possible, and bound each page.
        for start in range(0, len(text), 24000):
            self.parts.append(text_html(text[start:start + 24000]))
        self.chapters = [{'key': str(i), 'title': f'Part {i+1}'} for i in range(len(self.parts))]

    def pdf(self):
        from pypdf import PdfReader
        reader = PdfReader(self.path, strict=False)
        if reader.is_encrypted:
            raise DocumentError('protected')
        meta = reader.metadata or {}
        for name, key in [('title', '/Title'), ('author', '/Author'), ('description', '/Subject'),
                          ('subject', '/Keywords'), ('date', '/CreationDate')]:
            self.meta[name] = str(meta.get(key, '') or '')
        self.meta['pages'] = str(len(reader.pages))

    def kindle(self):
        data = self.read_file(64 * 1024 * 1024)
        if len(data) < 86 or data[60:68] not in {b'BOOKMOBI', b'TEXtREAd'}:
            raise DocumentError('invalid')
        count = struct.unpack_from('>H', data, 76)[0]
        if not count or count > 10000 or 78 + count * 8 > len(data):
            raise DocumentError('invalid')
        offsets = [struct.unpack_from('>I', data, 78 + i * 8)[0] for i in range(count)] + [len(data)]
        if offsets != sorted(offsets) or offsets[0] < 78 + count * 8:
            raise DocumentError('invalid')
        header = data[offsets[0]:offsets[1]]
        if len(header) < 16:
            raise DocumentError('invalid')
        compression, _, text_size, records, _, encryption = struct.unpack_from('>HHIHHH', header)
        if encryption:
            raise DocumentError('protected')
        self.meta['title'] = data[:32].split(b'\x00', 1)[0].decode('utf-8', errors='replace')
        encoding = 'cp1252'
        if header[16:20] == b'MOBI' and len(header) >= 132:
            length = struct.unpack_from('>I', header, 20)[0]
            encoding = 'utf-8' if struct.unpack_from('>I', header, 28)[0] == 65001 else 'cp1252'
            title_offset, title_length = struct.unpack_from('>II', header, 84)
            if title_length < 4000 and title_offset + title_length <= len(header):
                self.meta['title'] = header[title_offset:title_offset+title_length].decode(encoding, errors='replace')
            exth = 16 + length
            if header[exth:exth+4] == b'EXTH' and exth + 12 <= len(header):
                entries = struct.unpack_from('>I', header, exth + 8)[0]
                cursor = exth + 12
                fields = {100: 'author', 101: 'publisher', 103: 'description', 104: 'identifier', 105: 'subject', 106: 'date', 503: 'title', 524: 'language'}
                for _ in range(min(entries, 1000)):
                    if cursor + 8 > len(header):
                        break
                    code, size = struct.unpack_from('>II', header, cursor)
                    if size < 8 or cursor + size > len(header):
                        break
                    if code in fields:
                        value = header[cursor+8:cursor+size].decode(encoding, errors='replace')
                        key = fields[code]
                        self.meta[key] = (self.meta.get(key, '') + ', ' + value).strip(', ') if key == 'author' else value
                    cursor += size
        if compression not in {1, 2} or records >= len(offsets) - 1 or text_size > MAX_TEXT:
            self.unsupported = True
            return
        output = bytearray()
        for index in range(1, records + 1):
            record = data[offsets[index]:offsets[index+1]]
            if compression == 1:
                output.extend(record)
            else:
                cursor = 0
                while cursor < len(record):
                    byte = record[cursor]
                    cursor += 1
                    if 1 <= byte <= 8:
                        output.extend(record[cursor:cursor+byte])
                        cursor += byte
                    elif byte < 128:
                        output.append(byte)
                    elif byte >= 192:
                        output.extend((32, byte ^ 128))
                    else:
                        if cursor >= len(record):
                            raise DocumentError('invalid')
                        pair = ((byte & 63) << 8) | record[cursor]
                        cursor += 1
                        distance, length = pair >> 3, (pair & 7) + 3
                        if not distance or distance > len(output):
                            raise DocumentError('invalid')
                        for _ in range(length):
                            output.append(output[-distance])
                    if len(output) > MAX_TEXT + 65536:
                        raise DocumentError('limited')
        source = output[:text_size].decode(encoding, errors='replace')
        soup = BeautifulSoup(source, 'html.parser')
        for node in soup(['script', 'style']):
            node.decompose()
        self.text_sections(soup.get_text('\n\n'))

    def chapter(self, index):
        if not 0 <= index < len(self.chapters):
            raise DocumentError('invalid')
        key = self.chapters[index]['key']
        if self.kind == 'epub':
            return sanitize(decode(self.archive.read(key)), key, self.chapters, self.images)
        if self.kind in {'cbz', 'cbr'}:
            return '<img data-book-image="' + html.escape(key, quote=True) + '" alt="Comic page">'
        if self.kind == 'fb2':
            def render(node):
                tag = local(node.tag)
                if tag == 'image':
                    ref = next((v for k, v in node.attrib.items() if local(k) == 'href'), '')
                    return '<img data-book-image="' + html.escape(ref, quote=True) + '" alt="">' if ref in self.images else ''
                mapped = {'section':'section', 'title':'h2', 'p':'p', 'subtitle':'h3', 'emphasis':'em',
                          'strong':'strong', 'cite':'blockquote', 'poem':'blockquote', 'v':'p', 'empty-line':'br'}
                body = html.escape(node.text or '') + ''.join(render(child) + html.escape(child.tail or '') for child in node)
                target = mapped.get(tag, 'span')
                return f'<{target}>{body}</{target}>'
            return render(self.sections[index])
        return self.parts[index]

    def image(self, key):
        if key not in self.images:
            raise DocumentError('invalid')
        if self.kind == 'fb2':
            node = next(n for n in self.fb2.iter() if local(n.tag) == 'binary' and '#' + n.get('id', '') == key)
            text = node.text or ''
            if len(text) > MAX_IMAGE * 2:
                raise DocumentError('limited')
            data = b64decode(text)
        else:
            data = self.archive.read(key, MAX_IMAGE)
        if len(data) > MAX_IMAGE:
            raise DocumentError('limited')
        Image.MAX_IMAGE_PIXELS = 20_000_000
        with Image.open(BytesIO(data)) as original:
            if original.width * original.height > 20_000_000:
                raise DocumentError('limited')
            image = ImageOps.exif_transpose(original).convert('RGB')
            image.thumbnail((1800, 2400))
            output = BytesIO()
            image.save(output, 'JPEG', quality=85)
        return b64encode(output.getvalue()).decode('ascii')


def process(path, kind, action='inspect', section=0, resource=''):
    doc = None
    try:
        doc = Document.__new__(Document)
        doc.__init__(path, kind)
        result = {'metadata': doc.meta, 'chapters': [{'title': item['title']} for item in doc.chapters],
                  'has_cover': bool(doc.cover and doc.cover in doc.images), 'readable': bool(doc.chapters) or kind == 'pdf'}
        if not result['readable']:
            result['error'] = 'legacy' if getattr(doc, 'unsupported', False) else 'invalid'
        if action == 'read' and doc.chapters:
            if not 0 <= section < len(doc.chapters):
                return {'error': 'section'}
            result['html'] = doc.chapter(section)
        if action in {'image', 'cover'}:
            result = {'image': doc.image(doc.cover if action == 'cover' else resource)}
        return result
    except DocumentError as error:
        return {'error': str(error), 'metadata': {
            key: clean(value, 4000 if key == 'description' else 500)
            for key, value in getattr(doc, 'meta', {}).items() if value}}
    except Exception:
        return {'error': 'invalid', 'metadata': {
            key: clean(value, 4000 if key == 'description' else 500)
            for key, value in getattr(doc, 'meta', {}).items() if value}}
    finally:
        if doc:
            doc.close()


if __name__ == '__main__':
    import sys
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
        resource.setrlimit(resource.RLIMIT_FSIZE, (24 * 1024 * 1024, 24 * 1024 * 1024))
        if sys.platform != 'darwin':
            resource.setrlimit(resource.RLIMIT_AS, (768 * 1024 * 1024, 768 * 1024 * 1024))
    except (ImportError, OSError, ValueError):
        pass
    path, kind, action, section, resource, output = sys.argv[1:]
    result = process(path, kind, action, int(section), resource)
    Path(output).write_text(json.dumps(result), encoding='utf-8')
