import html as html_lib
import re
from functools import lru_cache
from pathlib import Path

from patchright.async_api import async_playwright

# vendor 脚本 (d3 / html2canvas / jspdf) 自托管目录. 跟 backend/app/main.py 挂载的
# /static/vendor/ 同一份文件. 用本地文件 inline 进 PDF HTML, 避免 playwright headless
# chromium 在 about:blank base 下解析相对路径失败.
_VENDOR_DIR = Path(__file__).resolve().parents[2] / 'static' / 'vendor'


@lru_cache(maxsize=8)
def _read_vendor_file(name: str) -> str:
    p = _VENDOR_DIR / name
    if not p.is_file():
        return ''
    try:
        return p.read_text(encoding='utf-8')
    except Exception:
        return ''


PDF_EXPAND_SCRIPT = """
(() => {
  document.querySelectorAll('details').forEach((node) => { node.open = true; });
  document.querySelectorAll('[aria-expanded="false"]').forEach((node) => node.setAttribute('aria-expanded', 'true'));
  document.querySelectorAll('[hidden]').forEach((node) => node.removeAttribute('hidden'));
  document.querySelectorAll('[style]').forEach((node) => {
    node.style.maxHeight = 'none';
    node.style.height = node.style.height === '0px' ? 'auto' : node.style.height;
    node.style.overflow = 'visible';
    node.style.display = node.style.display === 'none' ? 'block' : node.style.display;
  });
  document.querySelectorAll('.collapsed,.collapse,.is-collapsed,[data-collapsed="true"]').forEach((node) => {
    node.classList.remove('collapsed', 'is-collapsed');
    node.classList.add('show');
    node.removeAttribute('data-collapsed');
    node.style.maxHeight = 'none';
    node.style.overflow = 'visible';
    node.style.display = node.style.display === 'none' ? 'block' : node.style.display;
  });
  document.querySelectorAll('.nav-group').forEach((node) => {
    node.classList.remove('collapsed', 'is-collapsed');
  });
  document.querySelectorAll('.nav-items').forEach((node) => {
    node.style.display = 'block';
    node.style.maxHeight = 'none';
    node.style.overflow = 'visible';
  });
  document.querySelectorAll('.ep').forEach((node) => {
    node.classList.add('open');
  });
  document.querySelectorAll('.ep-b').forEach((node) => {
    node.style.display = 'block';
    node.style.maxHeight = 'none';
    node.style.overflow = 'visible';
  });
  document.querySelectorAll('.req-box').forEach((node) => {
    node.classList.add('open');
    node.style.maxHeight = 'none';
    node.style.overflow = 'visible';
  });
  document.querySelectorAll('.rh').forEach((node) => {
    node.classList.add('open');
    node.setAttribute('aria-expanded', 'true');
  });
  document.querySelectorAll('.rb').forEach((node) => {
    node.classList.add('show');
    node.style.display = 'block';
  });
  document.querySelectorAll('.tcp').forEach((node) => {
    node.classList.add('show');
    node.style.display = 'block';
    node.style.maxHeight = 'none';
    node.style.overflow = 'visible';
  });
  document.body.setAttribute('data-pdf-export', 'true');
})();
"""


def prepare_html_for_pdf(raw_html: str, title: str = '生成方案') -> str:
    source = str(raw_html or '')
    source = re.sub(r'<script\b[^>]*src=["\'][^"\']*(?:/@vite/client|/@react-refresh|/src/main\.jsx)[^"\']*["\'][^>]*>\s*</script>', '', source, flags=re.I)
    source = re.sub(r'@font-face\s*\{[^{}]*/__FONT_BASE__/[^{}]*\}', '', source, flags=re.I)

    # Inline vendor scripts (d3 / html2canvas / jspdf) so headless chromium
    # 不需要网络访问. 占位符 __VENDOR_BASE__ 仅在前端 sanitize 替换为 origin URL,
    # PDF 路径走本地文件 inline, 二者各自最稳的方案.
    def _inline_vendor(match: re.Match) -> str:
        filename = match.group(1)
        body = _read_vendor_file(filename)
        if not body:
            return ''  # 文件没部署到 backend/static/vendor — 静默剥离比 404 强.
        return f'<script>\n{body}\n</script>'
    source = re.sub(
        r'<script\b[^>]*src=["\']__VENDOR_BASE__/([^"\']+)["\'][^>]*>\s*</script>',
        _inline_vendor,
        source,
        flags=re.I,
    )
    escaped_title = html_lib.escape(str(title or '生成方案'), quote=False)
    print_css = """
<style>
@page { size: A4; margin: 12mm; }
html, body { min-height: auto !important; overflow: visible !important; }
body[data-pdf-export="true"] * { animation: none !important; transition: none !important; }
body[data-pdf-export="true"] details, body[data-pdf-export="true"] [hidden] { display: block !important; }
body[data-pdf-export="true"] .collapse, body[data-pdf-export="true"] .nav-items { display: block !important; max-height: none !important; overflow: visible !important; }
body[data-pdf-export="true"] .ep-b { display: block !important; max-height: none !important; overflow: visible !important; }
body[data-pdf-export="true"] .req-box { max-height: none !important; overflow: visible !important; }
body[data-pdf-export="true"] .rb, body[data-pdf-export="true"] .tcp { display: block !important; max-height: none !important; overflow: visible !important; }
</style>
"""
    if re.search(r'<html\b', source, flags=re.I):
        if re.search(r'<head\b[^>]*>', source, flags=re.I):
            return re.sub(r'<head\b([^>]*)>', lambda m: f'<head{m.group(1)}><title>{escaped_title}</title>{print_css}', source, count=1, flags=re.I)
        return re.sub(r'<html\b([^>]*)>', lambda m: f'<html{m.group(1)}><head><title>{escaped_title}</title>{print_css}</head>', source, count=1, flags=re.I)
    return f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escaped_title}</title>{print_css}</head><body>{source}</body></html>'


async def render_html_to_pdf(raw_html: str, title: str = '生成方案') -> bytes:
    html = prepare_html_for_pdf(raw_html, title=title)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={'width': 1440, 'height': 1200}, device_scale_factor=1)
            await page.set_content(html, wait_until='networkidle', timeout=30000)
            await page.wait_for_timeout(300)
            await page.evaluate(PDF_EXPAND_SCRIPT)
            await page.emulate_media(media='print')
            return await page.pdf(format='A4', print_background=True, margin={'top': '12mm', 'right': '12mm', 'bottom': '12mm', 'left': '12mm'})
        finally:
            await browser.close()
