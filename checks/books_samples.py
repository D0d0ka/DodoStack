"""Small synthetic documents; no user files or external downloads."""
from io import BytesIO
import struct
import zipfile
import zlib
from PIL import Image


def zipped(entries):
    output = BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, value in entries.items():
            archive.writestr(name, value)
    return output.getvalue()


def jpeg():
    output = BytesIO()
    Image.new('RGB', (32, 48), '#447755').save(output, 'JPEG')
    return output.getvalue()


def epub():
    return zipped({
        'mimetype': 'application/epub+zip',
        'META-INF/container.xml': '<container><rootfiles><rootfile full-path="OEBPS/book.opf"/></rootfiles></container>',
        'OEBPS/book.opf': '''<package xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata>
            <dc:title>Detected EPUB title</dc:title><dc:creator>Detected Author</dc:creator>
            <dc:description>&lt;b&gt;Detected description&lt;/b&gt;</dc:description>
            <dc:language>et</dc:language><dc:publisher>Fixture Press</dc:publisher>
            <dc:date>2024-01-02</dc:date><dc:identifier>9780000000000</dc:identifier><dc:subject>Fiction</dc:subject>
            </metadata><manifest><item id="nav" href="nav.xhtml" properties="nav" media-type="application/xhtml+xml"/>
            <item id="one" href="text/one.xhtml" media-type="application/xhtml+xml"/>
            <item id="two" href="text/two.xhtml" media-type="application/xhtml+xml"/>
            <item id="cover" href="images/cover.jpg" properties="cover-image" media-type="image/jpeg"/>
            </manifest><spine><itemref idref="one"/><itemref idref="two"/></spine></package>''',
        'OEBPS/nav.xhtml': '<nav><a href="text/one.xhtml">Opening</a><a href="text/two.xhtml">The ending</a></nav>',
        'OEBPS/text/one.xhtml': '''<html><body onload="alert(1)"><h1 id="opening">First chapter</h1><p>Hello, reader.</p>
            <script>secretScript()</script><style>@import 'https://tracker.invalid/a';</style>
            <img src="../images/cover.jpg" onerror="alert(1)"><img src="https://tracker.invalid/pixel">
            <a href="two.xhtml">Next chapter</a><iframe src="https://tracker.invalid"></iframe>
            <a href="javascript:alert(1)">Unsafe link</a><form><input value="secret"></form></body></html>''',
        'OEBPS/text/two.xhtml': '<html><body><h1>Second chapter</h1><p>The end.</p></body></html>',
        'OEBPS/images/cover.jpg': jpeg(),
    })


def docx():
    return zipped({'docProps/core.xml': '<core><title>Office title</title><creator>Office author</creator><description>Office description</description></core>',
                   'word/document.xml': '<document><body><p><r><t>Word paragraph</t></r></p><p><r><t>Second paragraph</t></r></p></body></document>'})


def odt():
    return zipped({'meta.xml': '<meta><title>ODT title</title><initial-creator>ODT author</initial-creator></meta>',
                   'content.xml': '<document><body><h>ODT chapter</h><p>Open document text.</p></body></document>'})


def fb2():
    from base64 import b64encode
    return ('''<FictionBook xmlns:l="http://www.w3.org/1999/xlink"><description><title-info>
        <book-title>FictionBook title</book-title><author><first-name>First</first-name><last-name>Last</last-name></author>
        <annotation><p>FB2 description</p></annotation><lang>et</lang><coverpage><image l:href="#cover"/></coverpage>
        </title-info></description><body><section><title><p>FB2 opening</p></title><p>FictionBook content.</p>
        <image l:href="#cover"/></section></body><binary id="cover" content-type="image/jpeg">'''
        + b64encode(jpeg()).decode() + '</binary></FictionBook>').encode()


def kindle(compression=1):
    text = b'<html><body><h1>Kindle chapter</h1><p>Kindle content.</p></body></html>'
    header = struct.pack('>HHIHHHH', compression, 0, len(text), 1, 4096, 0, 0)
    palm = bytearray(78)
    palm[:12] = b'Kindle title'
    palm[60:68] = b'BOOKMOBI'
    struct.pack_into('>H', palm, 76, 2)
    start = 78 + 16
    return bytes(palm) + struct.pack('>II', start, 0) + struct.pack('>II', start + len(header), 1) + header + text


def cbr():
    def header(kind, flags, body):
        raw = struct.pack('<BHH', kind, flags, 7 + len(body)) + body
        return struct.pack('<H', zlib.crc32(raw) & 0xffff) + raw
    data, name = jpeg(), b'001.jpg'
    main = header(0x73, 0, b'\x00' * 6)
    file = header(0x74, 0x8000, struct.pack('<IIBIIBBHI', len(data), len(data), 3,
        zlib.crc32(data), 0, 20, 0x30, len(name), 0o100600) + name)
    return b'Rar!\x1a\x07\x00' + main + file + data + header(0x7b, 0, b'')
