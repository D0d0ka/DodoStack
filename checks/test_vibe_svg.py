"""SVG generation, safe edits and real rasterization in temporary source."""
import hashlib
import io
import json
import unittest
from PIL import Image
from checks.test_vibe_tools import ToolTests
from builtin.vibeyourdodostack.svg_tools import validate_svg
from builtin.vibeyourdodostack.models import Problem

class SVGTests(unittest.TestCase):
    setUp = ToolTests.setUp
    execute = ToolTests.execute
    def test_create_edit_validate_render(self):
        result = self.execute('create_svg', {'path':'static/logo.svg','expected':'new','width':64,'height':64,
            'elements':json.dumps([{'tag':'circle','attrs':{'cx':'32','cy':'32','r':'24','fill':'red'}}])})
        self.execute('replace_text', {'path':'static/logo.svg','expected':result['revision'],'old':'fill="red"','new':'fill="blue"'})
        self.assertTrue(self.execute('validate_svg', {'path':'static/logo.svg'})['valid'])
        revision = hashlib.sha256(self.tree.read('static/logo.svg')).hexdigest()
        self.execute('svg_to_png', {'source':'static/logo.svg','path':'static/logo.png','expected':'new','source_revision':revision,'width':64,'height':64})
        with Image.open(io.BytesIO(self.tree.read('static/logo.png'))) as image:
            self.assertEqual(image.size, (64,64))
            self.assertEqual(image.convert('RGB').getpixel((32,32)), (0,0,255))
        self.tools.blocked_reads.add(('project','static/logo.svg'))
        with self.assertRaises(Problem):
            self.execute('validate_svg', {'path':'static/logo.svg'})

    def test_reject_active_external_and_malformed_svg(self):
        for content in (b'<svg><script/></svg>', b'<svg><image href="file:///private.txt"/></svg>',
                        b'<!DOCTYPE svg><svg/>', b'<svg><rect fill="url(https://example.com)"/></svg>',
                        b'<svg onload="alert(1)"/>', b'<svg>'):
            with self.subTest(content=content), self.assertRaises(Problem):
                validate_svg(content)
