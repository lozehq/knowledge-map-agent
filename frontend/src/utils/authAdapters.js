export function normalizeLoginRedirect(next) {
  const target = String(next || '').trim();
  if (!target.startsWith('/')) return '/';
  if (target.startsWith('//')) return '/';
  if (target === '/login' || target.startsWith('/login?')) return '/';
  return target;
}
