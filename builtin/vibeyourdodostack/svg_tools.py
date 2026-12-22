"""Bounded, self-contained SVG authoring; no external resources or scripts."""
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from .models import Problem

TAGS = {'svg','g','defs','path','rect','circle','ellipse','line','polyline','polygon','text','tspan','title','desc','linearGradient','radialGradient','stop'}
ATTRS = set('id x y x1 y1 x2 y2 cx cy r rx ry width height viewBox d points fill stroke stroke-width stroke-linecap stroke-linejoin opacity fill-opacity stroke-opacity transform font-family font-size font-weight text-anchor dominant-baseline offset stop-color stop-opacity gradientUnits gradientTransform'.split())

def validate_svg(content):
    if len(content) > 512*1024 or b'<!' in content or b'<?' in content:
        raise Problem('SVG must be bounded XML without declarations or entities.')
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        raise Problem('SVG XML is malformed.') from None
    nodes = list(root.iter())
    if len(nodes) > 1000 or root.tag not in {'svg','{http://www.w3.org/2000/svg}svg'}:
        raise Problem('SVG needs an svg root and at most 1000 elements.')
    for node in nodes:
        if node.tag.removeprefix('{http://www.w3.org/2000/svg}') not in TAGS:
            raise Problem('Unsupported SVG element. Use basic shapes, text, groups and gradients.')
        for key, value in node.attrib.items():
            if key not in ATTRS or len(value) > 64000:
                raise Problem('Unsupported SVG attribute.')
            if 'url' in value.lower() and not re.fullmatch(r'url\(#[A-Za-z][A-Za-z0-9_-]*\)', value):
                raise Problem('SVG external resources are forbidden; use local gradient IDs.')
    return root

def create_svg(width, height, elements):
    try:
        items = json.loads(elements)
        if not isinstance(items, list):
            raise ValueError()
        root = ET.Element('svg', xmlns='http://www.w3.org/2000/svg', width=str(width), height=str(height), viewBox=f'0 0 {width} {height}')
        def add(parent, children, depth=0):
            if depth > 12 or not isinstance(children, list) or len(children) > 1000:
                raise ValueError()
            for item in children:
                if not isinstance(item, dict) or set(item) - {'tag','attrs','text','children'}:
                    raise ValueError()
                node = ET.SubElement(parent, item['tag'], item.get('attrs', {}))
                node.text = item.get('text')
                add(node, item.get('children', []), depth+1)
        add(root, items)
        content = ET.tostring(root, encoding='utf-8')
    except (ValueError, KeyError, TypeError):
        raise Problem('Elements must be a JSON array of {tag, attrs: {name: string}, text?, children?}.') from None
    validate_svg(content)
    return content

def render_png(content, width, height):
    validate_svg(content)
    environment = {'PATH': os.defpath, **{key: value for key, value in os.environ.items()
                   if key.upper() in {'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP'}}}
    try:
        result = subprocess.run([sys.executable, '-I', str(Path(__file__).with_name('svg_worker.py')), str(width), str(height)], input=content, capture_output=True, timeout=12, env=environment)
    except subprocess.TimeoutExpired:
        raise Problem('SVG rendering timed out. Simplify the paths.') from None
    if result.returncode or not result.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
        raise Problem('SVG rendering unavailable or failed. Install service requirements, or simplify the SVG.')
    if len(result.stdout) > 512*1024:
        raise Problem('PNG exceeds the project file limit. Reduce its dimensions or detail.')
    return result.stdout
