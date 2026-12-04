export function parseSseFrames(buffer, onEvent) {
  let remaining = String(buffer || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  let idx;
  while ((idx = remaining.indexOf('\n\n')) >= 0) {
    const frame = remaining.slice(0, idx);
    remaining = remaining.slice(idx + 2);
    parseSseFrame(frame, onEvent);
  }
  return remaining;
}

export function parseSseFrame(frame, onEvent) {
  const dataLines = [];
  for (const rawLine of String(frame || '').split('\n')) {
    if (!rawLine || rawLine.startsWith(':')) continue;
    if (rawLine === 'data:') {
      dataLines.push('');
    } else if (rawLine.startsWith('data: ')) {
      dataLines.push(rawLine.slice(6));
    } else if (rawLine.startsWith('data:')) {
      dataLines.push(rawLine.slice(5));
    }
  }
  if (!dataLines.length) return;
  const data = dataLines.join('\n');
  if (!data || data === '[DONE]') return;
  try {
    onEvent?.(JSON.parse(data));
  } catch (e) {
    console.warn('SSE JSON parse error', e, data);
  }
}

