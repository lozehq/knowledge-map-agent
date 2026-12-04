const EXPORT_DATE_FORMAT = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit',
});

export function selectExportMessages(messages, selectedIds, selectionMode = false) {
  const list = Array.isArray(messages) ? messages : [];
  if (!selectionMode) return list.filter(Boolean);
  const ids = selectedIds instanceof Set ? selectedIds : new Set(selectedIds || []);
  return list.filter((msg) => ids.has(String(msg?.id)));
}

export function buildChatExportPayload({ title, messages, format, exportedAt = new Date().toISOString() }) {
  const safeTitle = sanitizeFilename(title || '聊天记录');
  if (format === 'markdown') {
    return {
      filename: `${safeTitle}.md`,
      mime: 'text/markdown;charset=utf-8',
      content: buildChatMarkdown({ title, messages, exportedAt }),
    };
  }
  if (format === 'html') {
    return {
      filename: `${safeTitle}.html`,
      mime: 'text/html;charset=utf-8',
      content: buildChatHtmlDocument({ title, messages, exportedAt, autoPrint: false }),
    };
  }
  if (format === 'pdf-print') {
    return {
      filename: `${safeTitle}-print.html`,
      mime: 'text/html;charset=utf-8',
      content: buildChatHtmlDocument({ title, messages, exportedAt, autoPrint: true }),
      openInPrintWindow: true,
    };
  }
  if (format === 'png') {
    return {
      filename: `${safeTitle}.png`,
      mime: 'image/svg+xml;charset=utf-8',
      content: buildChatPngSvg({ title, messages, exportedAt }),
      renderToPng: true,
    };
  }
  throw new Error(`Unsupported chat export format: ${format}`);
}

export function buildChatMarkdown({ title, messages, exportedAt = new Date().toISOString() }) {
  const lines = [`# ${title || '聊天记录'}`, '', `导出时间：${exportedAt}`, ''];
  for (const msg of Array.isArray(messages) ? messages : []) {
    const role = msg?.role === 'user' ? '用户' : msg?.role === 'system' ? '系统' : '助手';
    lines.push(`## ${role}`, '');
    const body = getMessageText(msg);
    if (body) lines.push(body, '');
    const files = Array.isArray(msg?.files) ? msg.files.filter(Boolean) : [];
    if (files.length) lines.push(`附件：${files.join('、')}`, '');
    if (msg?.think) lines.push('### 思考过程', '', String(msg.think), '');
    if (Array.isArray(msg?.tools) && msg.tools.length) {
      lines.push('### 工具调用', '');
      for (const tool of msg.tools) {
        lines.push(`- ${tool.label || tool.kind || '工具'}：${tool.status || 'unknown'}${tool.detail ? ` · ${tool.detail}` : ''}`);
        if (tool.userMessage) lines.push(`  - ${tool.userMessage}`);
        if (tool.nextStep) lines.push(`  - 建议：${tool.nextStep}`);
        for (const item of Array.isArray(tool.results) ? tool.results : []) {
          const title = item.title || item.url || '结果';
          lines.push(`  - [${title}](${item.url || '#'})${item.snippet ? ` — ${item.snippet}` : ''}`);
        }
      }
      lines.push('');
    }
    const meta = formatMessageMeta(msg?.meta);
    if (meta) lines.push(`> ${meta}`, '');
  }
  return lines.join('\n').replace(/\n{4,}/g, '\n\n\n').trimEnd() + '\n';
}

export function buildChatHtmlDocument({ title, messages, exportedAt = new Date().toISOString(), autoPrint = true }) {
  const docTitle = escapeHtml(title || '聊天记录');
  const exportTime = escapeHtml(formatExportTime(exportedAt));
  const body = buildChatHtmlBody({ title, messages, exportedAt });
  const printScript = autoPrint ? '<script>window.addEventListener("load",()=>setTimeout(()=>window.print(),80))</script>' : '';
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${docTitle}</title><style>${exportCss()}</style></head><body><main class="chat-export-page"><header><h1>${docTitle}</h1><p>导出时间：${exportTime}</p></header>${body}</main>${printScript}</body></html>`;
}

export function buildChatPngSvg({ title, messages, exportedAt = new Date().toISOString() }) {
  const html = `<div xmlns="http://www.w3.org/1999/xhtml" class="chat-export-image"><style>${exportCss()}</style><main class="chat-export-page image"><header><h1>${escapeHtml(title || '聊天记录')}</h1><p>导出时间：${escapeHtml(formatExportTime(exportedAt))}</p></header>${buildChatHtmlBody({ title, messages, exportedAt })}</main></div>`;
  const estimatedHeight = Math.max(720, 180 + (Array.isArray(messages) ? messages.length : 0) * 220);
  return `<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="${estimatedHeight}" viewBox="0 0 1080 ${estimatedHeight}"><foreignObject width="100%" height="100%">${html}</foreignObject></svg>`;
}

export function downloadTextFile(payload) {
  const blob = new Blob([payload.content], { type: payload.mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = payload.filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function buildChatPrintDocument({ title, bodyHtml, exportedAt = new Date().toISOString(), extraCss = '', autoPrint = true }) {
  const docTitle = escapeHtml(title || '聊天记录');
  const exportTime = escapeHtml(formatExportTime(exportedAt));
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${docTitle}</title><style>${extraCss}${exportCss()}${printDomCss()}</style></head><body><main class="chat-print-document"><header><h1>${docTitle}</h1><p>导出时间：${exportTime}</p></header><section class="chat-print-rendered">${bodyHtml || ''}</section></main>${autoPrint ? '<script>window.addEventListener("load",()=>setTimeout(()=>window.print(),80))</script>' : ''}</body></html>`;
}


export function downloadHtmlDomSnapshot({ title, sourceNode, selectedIds, exportedAt = new Date().toISOString() }) {
  if (!sourceNode) return false;
  const clone = cloneRenderedChatNode(sourceNode, selectedIds);
  const html = buildChatPrintDocument({
    title,
    bodyHtml: clone.innerHTML,
    exportedAt,
    extraCss: collectDocumentStyles(),
    autoPrint: false,
  });
  downloadTextFile({
    filename: `${sanitizeFilename(title || '聊天记录')}.html`,
    mime: 'text/html;charset=utf-8',
    content: html,
  });
  return true;
}

export function openPrintDomSnapshot({ title, sourceNode, selectedIds, exportedAt = new Date().toISOString() }) {
  if (!sourceNode) return false;
  const clone = cloneRenderedChatNode(sourceNode, selectedIds);
  const html = buildChatPrintDocument({
    title,
    bodyHtml: clone.innerHTML,
    exportedAt,
    extraCss: collectDocumentStyles(),
  });
  return openHtmlDocument({ content: html, filename: `${sanitizeFilename(title || '聊天记录')}-print.html`, mime: 'text/html;charset=utf-8' });
}

export async function downloadPngDomSnapshot({ title, sourceNode, selectedIds, exportedAt = new Date().toISOString() }) {
  if (!sourceNode) return false;
  const clone = cloneRenderedChatNode(sourceNode, selectedIds);
  const width = Math.max(900, Math.ceil(sourceNode.getBoundingClientRect?.().width || 900));
  const height = Math.max(720, Math.ceil(sourceNode.scrollHeight || sourceNode.getBoundingClientRect?.().height || 720) + 160);
  const bodyHtml = `<main xmlns="http://www.w3.org/1999/xhtml" class="chat-print-document chat-print-image"><header><h1>${escapeHtml(title || '聊天记录')}</h1><p>导出时间：${escapeHtml(formatExportTime(exportedAt))}</p></header><section class="chat-print-rendered">${toXmlSafeHtml(clone.innerHTML)}</section></main>`;
  // NOTE: SVG foreignObject does NOT support CSS variables (var(--xxx)), so we use
  // only the fully-inlined exportCss() + printDomCss() styles instead of collectDocumentStyles().
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><foreignObject width="100%" height="100%"><div xmlns="http://www.w3.org/1999/xhtml"><style>${toXmlSafeCss(exportCss() + printDomCss())}</style>${bodyHtml}</div></foreignObject></svg>`;
  return downloadPngFromSvgPayload({ filename: `${sanitizeFilename(title || '聊天记录')}.png`, mime: 'image/svg+xml;charset=utf-8', content: svg });
}

export function openPrintHtml(payload) {
  return openHtmlDocument(payload);
}

export function openHtmlDocument(payload) {
  const blob = new Blob([payload.content], { type: payload.mime || 'text/html;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const win = window.open(url, '_blank');
  if (!win) {
    URL.revokeObjectURL(url);
    downloadTextFile(payload);
    return false;
  }
  window.setTimeout(() => URL.revokeObjectURL(url), 30000);
  return true;
}

export async function downloadPngFromSvgPayload(payload) {
  const svg = payload.content;
  const svgBlob = new Blob([svg], { type: 'image/svg+xml;charset=utf-8' });
  const url = URL.createObjectURL(svgBlob);
  try {
    const img = await loadImage(url);
    const canvas = document.createElement('canvas');
    canvas.width = img.naturalWidth || 1080;
    canvas.height = img.naturalHeight || 720;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#f8fafc';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0);
    const pngUrl = canvas.toDataURL('image/png');
    const a = document.createElement('a');
    a.href = pngUrl;
    a.download = payload.filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    return true;
  } catch {
    downloadTextFile({ ...payload, filename: payload.filename.replace(/\.png$/i, '.svg') });
    return false;
  } finally {
    URL.revokeObjectURL(url);
  }
}


export function collectDocumentStyles(doc = typeof document !== 'undefined' ? document : null) {
  if (!doc) return '';
  const chunks = [];
  for (const sheet of Array.from(doc.styleSheets || [])) {
    try {
      const rules = Array.from(sheet.cssRules || []).map((rule) => rule.cssText).join('\n');
      if (rules) chunks.push(rules);
    } catch {
      if (sheet.href) chunks.push(`@import url("${sheet.href}");`);
    }
  }
  return chunks.join('\n');
}

function cloneRenderedChatNode(sourceNode, selectedIds) {
  const clone = sourceNode.cloneNode(true);
  const ids = selectedIds instanceof Set ? selectedIds : new Set(selectedIds || []);
  if (ids.size) {
    clone.querySelectorAll('[data-chat-message-id]').forEach((node) => {
      if (!ids.has(String(node.getAttribute('data-chat-message-id')))) node.remove();
    });
  }
  clone.querySelectorAll('.chat-export-select,.msg-actions,.msg-foot-actions,.msg-fold-banner,.msg-cursor').forEach((el) => el.remove());
  clone.querySelectorAll('details').forEach((node) => { node.open = true; });
  clone.querySelectorAll('[hidden]').forEach((node) => node.removeAttribute('hidden'));
  clone.querySelectorAll('[aria-expanded="false"]').forEach((node) => node.setAttribute('aria-expanded', 'true'));
  return clone;
}

function toXmlSafeHtml(value) {
  return String(value || '')
    .replace(/<br>/gi, '<br />')
    .replace(/<hr>/gi, '<hr />')
    .replace(/<img([^>]*)>/gi, '<img$1 />')
    .replace(/<input([^>]*)>/gi, '<input$1 />')
    .replace(/&nbsp;/g, '&#160;');
}

function toXmlSafeCss(value) {
  return String(value || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function buildChatHtmlBody({ messages }) {
  return `<section class="chat-export-messages">${(Array.isArray(messages) ? messages : []).map(renderMessageHtml).join('')}</section>`;
}

function renderMessageHtml(msg) {
  const role = msg?.role === 'user' ? '用户' : msg?.role === 'system' ? '系统' : '助手';
  const roleClass = msg?.role === 'user' ? 'user' : msg?.role === 'system' ? 'system' : 'assistant';
  const text = escapeHtml(getMessageText(msg)).replace(/\n/g, '<br />');
  const files = Array.isArray(msg?.files) && msg.files.length ? `<div class="files">附件：${escapeHtml(msg.files.join('、'))}</div>` : '';
  const think = msg?.think ? `<details><summary>思考过程</summary><pre>${escapeHtml(msg.think)}</pre></details>` : '';
  const tools = Array.isArray(msg?.tools) && msg.tools.length ? `<div class="tools"><strong>工具调用</strong>${msg.tools.map(renderToolHtml).join('')}</div>` : '';
  const meta = formatMessageMeta(msg?.meta);
  return `<article class="message ${roleClass}"><div class="role">${role}</div><div class="bubble"><div class="content">${text || '<span class="muted">（空消息）</span>'}</div>${files}${think}${tools}${meta ? `<div class="meta">${escapeHtml(meta)}</div>` : ''}</div></article>`;
}

function renderToolHtml(tool) {
  const results = (Array.isArray(tool?.results) ? tool.results : []).map((item) => `<li><a href="${escapeAttribute(item.url || '#')}">${escapeHtml(item.title || item.url || '结果')}</a>${item.snippet ? `<p>${escapeHtml(item.snippet)}</p>` : ''}</li>`).join('');
  return `<div class="tool"><div>${escapeHtml(tool?.label || tool?.kind || '工具')} · ${escapeHtml(tool?.status || 'unknown')}${tool?.detail ? ` · ${escapeHtml(tool.detail)}` : ''}</div>${tool?.userMessage ? `<p>${escapeHtml(tool.userMessage)}</p>` : ''}${tool?.nextStep ? `<p>建议：${escapeHtml(tool.nextStep)}</p>` : ''}${results ? `<ol>${results}</ol>` : ''}</div>`;
}

function getMessageText(msg) {
  if (!msg) return '';
  if (typeof msg.text === 'string') return msg.text;
  if (typeof msg.content === 'string') return msg.content;
  if (Array.isArray(msg.blocks)) return msg.blocks.map((b) => b?.text || b?.title || b?.code || '').filter(Boolean).join('\n\n');
  return '';
}

function formatMessageMeta(meta) {
  if (!meta) return '';
  const parts = [];
  if (meta.time) parts.push(String(meta.time));
  if (Number(meta.tokensUsed) > 0) parts.push(`tokens ${meta.tokensUsed}`);
  if (Number.isFinite(Number(meta.cost))) parts.push(`$${Number(meta.cost).toFixed(3)}`);
  if (Number(meta.usage?.totalLatencyMs) > 0) parts.push(`${(Number(meta.usage.totalLatencyMs) / 1000).toFixed(1)}s`);
  if (meta.usage?.model) parts.push(String(meta.usage.model));
  return parts.join(' · ');
}

function sanitizeFilename(value) {
  return String(value || '聊天记录').replace(/[\\/:*?"<>|]/g, '-').replace(/\s+/g, ' ').trim().slice(0, 80) || '聊天记录';
}

function formatExportTime(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value || '');
  return EXPORT_DATE_FORMAT.format(date);
}

function escapeHtml(value) {
  return String(value || '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
}

function escapeAttribute(value) {
  return escapeHtml(value).replace(/`/g, '&#96;');
}

function loadImage(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = reject;
    img.src = url;
  });
}

function printDomCss() {
  return `html,body{margin:0;padding:0;overflow:auto;height:auto;min-height:100%}
.chat-print-document{max-width:920px;margin:0 auto;padding:32px 24px}
.chat-print-rendered{overflow:visible}
.chat-print-rendered .chat-messages-inner{max-width:none;padding:0;gap:18px;display:grid}
.chat-print-rendered .msg{break-inside:avoid;margin-bottom:18px}
.chat-print-rendered .msg-user{display:flex;justify-content:flex-end}
.chat-print-rendered .msg-user-bubble{max-width:78%;background:#eef2ff;border:1px solid #c7d2fe;border-radius:18px;padding:14px 16px}
.chat-print-rendered .msg-user-text{color:#1a1d2e;line-height:1.65}
.chat-print-rendered .msg-assistant{display:flex;gap:12px}
.chat-print-rendered .msg-assistant-body{flex:1;background:#fff;border:1px solid #e2e8f0;border-radius:18px;padding:16px 18px;box-shadow:none}
.chat-print-rendered .msg-avatar{display:none}
.chat-print-rendered .msg-content{color:#1a1d2e}
.chat-print-rendered .msg-md{line-height:1.72;color:#1a1d2e;font-size:.9rem}
.chat-print-rendered .msg-md h1,.chat-print-rendered .msg-md h2,.chat-print-rendered .msg-md h3{margin:1em 0 .5em;color:#0f172a}
.chat-print-rendered .msg-md h1{font-size:1.4rem;font-weight:700;border-bottom:1px solid #e2e8f0;padding-bottom:8px}
.chat-print-rendered .msg-md h2{font-size:1.15rem;font-weight:600}
.chat-print-rendered .msg-md h3{font-size:1rem;font-weight:600}
.chat-print-rendered .msg-md p{margin:8px 0;line-height:1.72}
.chat-print-rendered .msg-md ul,.chat-print-rendered .msg-md ol{margin:8px 0 12px;padding-left:22px}
.chat-print-rendered .msg-md li{margin-bottom:4px;line-height:1.68}
.chat-print-rendered .msg-md strong{font-weight:700;color:#0f172a}
.chat-print-rendered .msg-md a{color:#4338ca;text-decoration:underline}
.chat-print-rendered .msg-md table{width:100%;border-collapse:collapse;margin:12px 0;font-size:.82rem;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden}
.chat-print-rendered .msg-md thead{background:linear-gradient(135deg,rgba(99,102,241,.08),rgba(6,182,212,.04))}
.chat-print-rendered .msg-md th{padding:10px 12px;text-align:left;font-weight:700;color:#1a1d2e;border-bottom:1px solid #e2e8f0;font-size:.78rem}
.chat-print-rendered .msg-md td{padding:9px 12px;border-bottom:1px solid #f1f5f9;color:#334155}
.chat-print-rendered .msg-md tr:last-child td{border-bottom:none}
.chat-print-rendered .msg-md code:not(pre code){display:inline-block;padding:1px 6px;background:#eef2ff;color:#4338ca;font-family:monospace;font-size:.82em;border-radius:4px;border:1px solid #c7d2fe}
.chat-print-rendered .msg-md pre{background:#0f172a;color:#e2e8f0;padding:14px 18px;margin:14px 0;border-radius:10px;overflow-x:auto;font-family:monospace;font-size:.8rem;line-height:1.6}
.chat-print-rendered .msg-md pre code{background:transparent;padding:0;border:none;color:inherit}
.chat-print-rendered .msg-md blockquote{border-left:3px solid #c7d2fe;padding:4px 14px;margin:10px 0;background:#f8fafc;color:#475569;border-radius:0 6px 6px 0}
.chat-print-rendered .msg-md hr{border:none;border-top:1px solid #e2e8f0;margin:20px 0}
.chat-print-rendered .tool-timeline-head{border:1px solid #e2e8f0;border-radius:12px;padding:10px 12px}
.chat-print-rendered .tool-timeline-rail{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:8px}
.chat-print-rendered .tool-card{box-shadow:none;border:1px solid #e2e8f0;border-radius:8px;padding:8px 10px;background:#f8fafc}
.chat-print-rendered svg{max-width:100%}
/* RichBlocks styles (when backend returns blocks array instead of markdown) */
.chat-print-rendered .msg-h1{margin:18px 0 8px;font-size:17px;font-weight:700;color:#0f172a;border-bottom:1px solid #e2e8f0;padding-bottom:8px}
.chat-print-rendered .msg-h2{margin:14px 0 6px;font-size:15px;font-weight:600;color:#0f172a;display:flex;align-items:center;gap:8px}
.chat-print-rendered .msg-h2::before{content:'';width:3px;height:14px;background:#6366f1;border-radius:2px}
.chat-print-rendered .msg-h3{margin:10px 0 4px;font-size:14px;font-weight:600;color:#1e293b}
.chat-print-rendered .msg-para{margin:6px 0;font-size:14px;line-height:1.65;color:#334155}
.chat-print-rendered .msg-bullet{position:relative;padding-left:18px;font-size:14px;line-height:1.65;margin:3px 0;color:#334155}
.chat-print-rendered .msg-bullet::before{content:'·';position:absolute;left:6px;color:#6366f1;font-weight:bold}
.chat-print-rendered .msg-link{color:#4338ca;text-decoration:none;border-bottom:1px solid rgba(99,102,241,.35)}
.chat-print-rendered .msg-table-wrap{margin:14px 0;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden;background:#fff}
.chat-print-rendered .msg-table{width:100%;border-collapse:collapse;font-size:12px}
.chat-print-rendered .msg-table th{text-align:left;padding:10px 12px;background:linear-gradient(135deg,rgba(99,102,241,.06),rgba(6,182,212,.03));color:#1e293b;font-weight:600;font-size:11px;border-bottom:1px solid #e2e8f0}
.chat-print-rendered .msg-table td{padding:10px 12px;vertical-align:top;font-size:12px;line-height:1.55;color:#334155;border-bottom:1px solid #f1f5f9}
.chat-print-rendered .msg-table tr:last-child td{border-bottom:none}
.chat-print-rendered .msg-callout{margin:12px 0;padding:12px 14px;border-radius:8px;border-left:3px solid #6366f1;background:#eef2ff}
.chat-print-rendered .msg-cite{display:inline-block;font-size:9px;font-weight:700;color:#4338ca;background:#eef2ff;padding:1px 4px;border-radius:3px;vertical-align:super}
.chat-print-rendered .msg-thinking{margin-bottom:12px;border:1px solid #e2e8f0;border-radius:10px;overflow:hidden}
.chat-print-rendered .msg-thinking-head{display:flex;align-items:center;gap:8px;padding:10px 14px;background:#f8fafc;font-size:12px;color:#64748b}
.chat-print-rendered .msg-thinking-body{padding:12px 14px;font-size:13px;color:#64748b;line-height:1.65;background:#fff}
@media print{.chat-print-document{padding:10mm}.chat-print-rendered .msg{break-inside:avoid}}`;
}

function exportCss() {
  return `body{margin:0;background:#f8fafc;color:#0f172a;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}.chat-export-page{max-width:900px;margin:0 auto;padding:40px 28px}.chat-export-page.image{max-width:none;padding:42px}header{border-bottom:1px solid #e2e8f0;margin-bottom:28px;padding-bottom:18px}h1{font-size:28px;margin:0 0 8px}p{line-height:1.65}.chat-export-messages{display:grid;gap:18px}.message{display:grid;grid-template-columns:72px 1fr;gap:12px;align-items:start}.role{font-weight:700;color:#64748b;padding-top:10px}.bubble{border:1px solid #e2e8f0;border-radius:18px;padding:16px 18px;background:#fff;box-shadow:0 10px 30px rgba(15,23,42,.06)}.message.user .bubble{background:#eef2ff;border-color:#c7d2fe}.message.system .bubble{background:#fff7ed;border-color:#fed7aa}.content{white-space:normal;line-height:1.7}.files,.meta{margin-top:10px;font-size:12px;color:#64748b}.tools{margin-top:14px;padding-top:12px;border-top:1px dashed #cbd5e1}.tool{margin-top:10px;padding:10px;border-radius:12px;background:#f8fafc}.tool ol{margin:8px 0 0 20px}.tool p{margin:4px 0;color:#475569}details{margin-top:12px}pre{white-space:pre-wrap;background:#f1f5f9;border-radius:12px;padding:12px}.muted{color:#94a3b8}@media print{body{background:white}.chat-export-page{max-width:none;padding:18mm}.bubble{box-shadow:none}.message{break-inside:avoid}}`;
}
