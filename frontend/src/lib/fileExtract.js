export const LIMITS = {
  perFile: 10 * 1024 * 1024,
  totalAdded: 30 * 1024 * 1024,
};

const IMAGE_MIMES = new Set([
  'image/png', 'image/jpeg', 'image/jpg', 'image/webp',
  'image/gif', 'image/bmp',
]);

function extOf(name = '') {
  const m = /\.([a-z0-9]+)$/i.exec(name);
  return m ? m[1].toLowerCase() : '';
}

function classify(file) {
  const mime = String(file?.type || '').toLowerCase();
  const ext = extOf(file?.name || '');
  if (IMAGE_MIMES.has(mime) || ['png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp'].includes(ext)) return 'image';
  if (mime === 'application/pdf' || ext === 'pdf') return 'pdf';
  if (mime.includes('wordprocessingml') || ext === 'docx') return 'docx';
  if (mime.includes('spreadsheetml') || ['xlsx', 'xls'].includes(ext)) return 'xlsx';
  if (mime === 'text/csv' || ext === 'csv') return 'csv';
  if (mime.startsWith('text/') || ['txt', 'md', 'json', 'log', 'yml', 'yaml', 'html', 'xml'].includes(ext)) return 'text';
  return 'unknown';
}

async function readAsDataURL(file) {
  if (typeof FileReader !== 'undefined') {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(r.result);
      r.onerror = () => reject(r.error);
      r.readAsDataURL(file);
    });
  }
  const buffer = await file.arrayBuffer();
  const base64 = typeof Buffer !== 'undefined'
    ? Buffer.from(buffer).toString('base64')
    : btoa(String.fromCharCode(...new Uint8Array(buffer)));
  return `data:${file.type || 'application/octet-stream'};base64,${base64}`;
}

async function readAsText(file) {
  if (typeof file?.text === 'function') return file.text();
  if (typeof FileReader !== 'undefined') {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(r.result);
      r.onerror = () => reject(r.error);
      r.readAsText(file, 'utf-8');
    });
  }
  const buffer = await file.arrayBuffer();
  return new TextDecoder('utf-8').decode(buffer);
}

async function readAsArrayBuffer(file) {
  if (typeof file?.arrayBuffer === 'function') return file.arrayBuffer();
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result);
    r.onerror = () => reject(r.error);
    r.readAsArrayBuffer(file);
  });
}

async function extractPdf(file) {
  const pdfjs = await import('pdfjs-dist/legacy/build/pdf.mjs');
  const workerUrl = (await import('pdfjs-dist/legacy/build/pdf.worker.mjs?url')).default;
  pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;
  const data = await readAsArrayBuffer(file);
  const pdf = await pdfjs.getDocument({ data }).promise;
  const pages = [];
  for (let i = 1; i <= pdf.numPages; i++) {
    const page = await pdf.getPage(i);
    const content = await page.getTextContent();
    const buf = [];
    for (const it of content.items) {
      if (it.str) buf.push(it.str);
      if (it.hasEOL) buf.push('\n');
    }
    pages.push(buf.join('').replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n'));
    page.cleanup();
  }
  return pages.join('\n\n───── 分页 ─────\n\n').trim();
}

async function extractDocx(file) {
  const mammoth = await import('mammoth');
  const arrayBuffer = await readAsArrayBuffer(file);
  const { value } = await mammoth.extractRawText({ arrayBuffer });
  return value.trim();
}

async function extractXlsx(file) {
  const ExcelJS = (await import('exceljs')).default;
  const wb = new ExcelJS.Workbook();
  await wb.xlsx.load(await readAsArrayBuffer(file));
  const parts = [];
  wb.eachSheet((ws) => {
    parts.push(`### Sheet: ${ws.name}`);
    const rows = [];
    ws.eachRow({ includeEmpty: false }, (row) => {
      rows.push((row.values || []).slice(1).map(cellText));
    });
    parts.push(markdownTable(rows));
  });
  return parts.filter(Boolean).join('\n').trim();
}

function cellText(v) {
  if (v == null) return '';
  if (v instanceof Date) return v.toISOString().slice(0, 10);
  if (typeof v !== 'object') return String(v);
  if (Array.isArray(v.richText)) return v.richText.map((r) => r.text || '').join('');
  if (v.text != null) return String(v.text);
  if (v.result != null) return String(v.result);
  if (v.error) return String(v.error);
  return JSON.stringify(v);
}

function extractCsv(text) {
  if (text.charCodeAt(0) === 0xFEFF) text = text.slice(1);
  const rows = [];
  let cur = [];
  let buf = '';
  let inQuotes = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"' && text[i + 1] === '"') { buf += '"'; i++; }
      else if (ch === '"') inQuotes = false;
      else buf += ch;
    } else if (ch === '"') inQuotes = true;
    else if (ch === ',') { cur.push(buf); buf = ''; }
    else if (ch === '\n') { cur.push(buf); rows.push(cur); cur = []; buf = ''; }
    else if (ch !== '\r') buf += ch;
  }
  if (buf || cur.length) { cur.push(buf); rows.push(cur); }
  return markdownTable(rows);
}

function markdownTable(rows) {
  if (!rows.length) return '';
  const cols = rows.reduce((n, r) => Math.max(n, r.length), 0);
  const norm = rows.map((r) => r.concat(Array(cols - r.length).fill('')));
  const esc = (s) => String(s).replace(/\|/g, '\\|').replace(/\n/g, ' ');
  return [
    '| ' + norm[0].map(esc).join(' | ') + ' |',
    '| ' + norm[0].map(() => '---').join(' | ') + ' |',
    ...norm.slice(1).map((r) => '| ' + r.map(esc).join(' | ') + ' |'),
  ].join('\n');
}

export async function extractFile(file) {
  if (!file) return { type: 'error', error: '文件为空' };
  if (file.size > LIMITS.perFile) return { type: 'error', name: file.name, size: file.size, error: `单文件超过 ${LIMITS.perFile / 1024 / 1024}MB 上限` };
  const kind = classify(file);
  const base = { name: file.name, size: file.size };
  try {
    if (kind === 'image') return { type: 'image', ...base, base64: await readAsDataURL(file), mime: file.type || 'image/png' };
    if (kind === 'pdf') return { type: 'text', ...base, text: (await extractPdf(file)) || '_(未能从 PDF 中提取到文本,可能是扫描件)_' };
    if (kind === 'docx') return { type: 'text', ...base, text: await extractDocx(file) };
    if (kind === 'xlsx') return { type: 'text', ...base, text: await extractXlsx(file) };
    if (kind === 'csv') return { type: 'text', ...base, text: extractCsv(await readAsText(file)) };
    if (kind === 'text') return { type: 'text', ...base, text: await readAsText(file) };
    return { type: 'error', ...base, error: `不支持的文件类型: ${file.type || extOf(file.name) || '?'}` };
  } catch (err) {
    return { type: 'error', ...base, error: `解析失败: ${err?.message || err}` };
  }
}

export function humanSize(bytes) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
  return (bytes / 1024 / 1024).toFixed(1) + ' MB';
}
