export function adaptKbListItem(k) {
  const chunks = Number.isFinite(Number(k?.chunk_count))
    ? Number(k.chunk_count)
    : Number.isFinite(Number(k?.chunks))
      ? Number(k.chunks)
      : 0;
  return {
    id:     'kb' + k.id,
    name:   k.name,
    desc:   k.description || '',
    docs:   k.doc_count || 0,
    chunks,
    time:   (k.created_at || '').slice(0, 10),
  };
}
