// src/components/MarkdownView.jsx — safe markdown → HTML rendering
//
// Why:
//   Backend chat /jobs/result text is GitHub-flavored markdown (headers,
//   tables, fenced code, links). Proto's RichBlocks only handles a custom
//   "block array" format that backend doesn't emit — for plain markdown
//   strings we need a real parser.
//
// Stack:
//   marked v18      — fast, ~30kb, GFM enabled by default in v15+
//   DOMPurify v3    — XSS sanitization. We don't trust LLM output even
//                     though it goes through our backend; an injected
//                     <script> in user prompt → assistant reply → DOM
//                     would otherwise execute. ALLOW_DATA_ATTR=true keeps
//                     marked's id="..." anchors for TOC links.
//
// Performance: useMemo so re-renders on parent state change don't
// reparse. Important during SSE streaming where the parent re-renders
// 10+ times/sec; without memoization the marked.parse cost stacks up.

import { useMemo } from 'react';
import { marked } from 'marked';
import DOMPurify from 'dompurify';

// One-time configuration — applies to all marked.parse calls in this app.
marked.setOptions({
  gfm: true,        // tables, task lists, strikethrough, autolink
  breaks: true,     // single \n → <br> (chat messages use soft breaks)
});

export default function MarkdownView({ content, className }) {
  const html = useMemo(() => {
    if (!content) return '';
    try {
      const raw = marked.parse(content, { async: false });
      return DOMPurify.sanitize(raw, {
        // Keep relative anchors (#section-id) for TOC navigation, plus
        // common attributes our content uses. Strip event handlers &
        // <script> by default (DOMPurify defaults).
        ALLOW_DATA_ATTR: true,
        ADD_ATTR: ['target', 'rel'],
      });
    } catch (e) {
      console.warn('Markdown parse error', e);
      return String(content).replace(/[<>&]/g, (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;' }[c]));
    }
  }, [content]);

  return (
    <div
      className={className || 'markdown-body'}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}
