export function adaptSkillListItem(s = {}) {
  return {
    id: String(s.id || ''),
    name: String(s.name || s.id || '未命名技能'),
    desc: String(s.description || s.desc || ''),
    refs: Number.isFinite(Number(s.ref_count ?? s.refs)) ? Number(s.ref_count ?? s.refs) : 0,
    uses: Number.isFinite(Number(s.uses)) ? Number(s.uses) : 0,
    time: String(s.mtime_iso || s.time || '').slice(0, 10),
    cached: !!s.cached,
  };
}

export function adaptSkillDetail(detail = {}) {
  const references = Array.isArray(detail.references)
    ? detail.references.map((ref) => ({
      name: String(ref?.name || 'reference.md'),
      content: String(ref?.content || ''),
      size: Number.isFinite(Number(ref?.size)) ? Number(ref.size) : String(ref?.content || '').length,
    }))
    : [];
  return {
    id: String(detail.id || ''),
    prompt: String(detail.prompt || ''),
    references,
    frontmatter: formatSkillMeta(detail.meta),
  };
}

export function mergeSkillDetail(summary = {}, detail = {}) {
  return {
    ...summary,
    ...adaptSkillDetail(detail),
  };
}

export function formatSkillMeta(meta = {}) {
  const entries = Object.entries(meta || {});
  if (!entries.length) return '---\n---';
  const lines = entries.map(([key, value]) => {
    if (Array.isArray(value)) return `${key}: [${value.map(String).join(', ')}]`;
    if (value && typeof value === 'object') return `${key}: ${JSON.stringify(value)}`;
    return `${key}: ${String(value)}`;
  });
  return `---\n${lines.join('\n')}\n---`;
}
