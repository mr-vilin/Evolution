"""严格静态 SVG 子集。只把重新序列化的文档交给隔离的渲染进程。"""
from io import BytesIO
import os
from pathlib import Path
import re
import subprocess
import sys
from xml.etree import ElementTree as ET

from defusedxml.ElementTree import fromstring
from PIL import Image


def reference_type(data):
    try:
        with Image.open(BytesIO(data), formats=['PNG', 'JPEG']) as image:
            if image.width * image.height > 16_000_000 or getattr(image, 'is_animated', False):
                raise ValueError
            image.load()
            return Image.MIME[image.format]
    except (OSError, SyntaxError, Image.DecompressionBombError, ValueError, OverflowError):
        raise ValueError('参考图须为不超过 1600 万像素的静态 PNG 或 JPEG') from None


def check_style(value):
    if re.search(r'@|\\|/\*|url\s*\(\s*(?!\s*["\x27]?#[\w.:-]+["\x27]?\s*\))|animation\s*[:\-]', value, re.I):
        raise ValueError('不支持外部资源或动态样式')


def validate(data):
    try:
        root = fromstring(data.decode('utf-8-sig'), forbid_dtd=True)
    except (ValueError, ET.ParseError, LookupError):
        raise ValueError('SVG 必须是无 DTD 的 UTF-8 XML') from None
    ns = '{http://www.w3.org/2000/svg}'
    if root.tag not in ('svg', ns + 'svg'):
        raise ValueError('缺少 SVG 根元素')
    pending = [(root, 1)]
    count = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        if depth > 100 or count > 50000:
            raise ValueError('SVG 结构过于复杂')
        tag = node.tag.split('}')[-1].lower()
        if tag.startswith('animate') or tag in {
            'script', 'foreignobject', 'set', 'discard', 'iframe', 'audio', 'video', 'handler', 'link',
        }:
            raise ValueError('仅支持无脚本、无动画的静态 SVG')
        for name, value in node.attrib.items():
            key = name.split('}')[-1].lower()
            if key.startswith('on') or key in {'src', 'base'}:
                raise ValueError('不支持事件或外部资源')
            if key == 'href' and not re.fullmatch(r'#[\w.:-]+', value):
                raise ValueError('仅允许文档内部引用')
            if key == 'style' or 'url' in value.lower():
                check_style(value)
        if tag == 'style':
            check_style(''.join(node.itertext()))
        pending.extend((child, depth + 1) for child in node)
    ET.register_namespace('', ns[1:-1])
    return ET.tostring(root, encoding='utf-8')


def render(data):
    try:
        result = subprocess.run([sys.executable, str(Path(__file__).resolve())],
                                input=validate(data), capture_output=True, timeout=20,
                                env={k: v for k, v in os.environ.items() if k.upper() in {
                                    'SYSTEMROOT', 'WINDIR', 'PATH', 'PYTHONPATH', 'FONTCONFIG_PATH', 'TEMP', 'TMP'}})
        if result.returncode or not result.stdout.startswith(b'\x89PNG'):
            raise ValueError
        return result.stdout
    except (ValueError, subprocess.TimeoutExpired):
        raise ValueError('SVG 渲染失败，请检查画布尺寸、格式和复杂度') from None


if __name__ == '__main__':
    if sys.platform == 'linux':
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
        resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
    import resvg_py
    sys.stdout.buffer.write(resvg_py.svg_to_bytes(
        svg_string=sys.stdin.buffer.read().decode('utf-8'), width=1600, height=1600,
        font_family='Noto Sans CJK SC'))
