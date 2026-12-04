// 跨 secure / non-secure context 的 clipboard 兼容 helper.
//
// 背景: navigator.clipboard 仅在 secure context (HTTPS / localhost) 下可用.
// 我们生产是 http://YOUR_SERVER_IP:8091 (HTTP), 直接调用 navigator.clipboard
// .writeText() 会抛 "Cannot read properties of undefined (reading 'writeText')".
//
// 设计:
//   - Path A (现代): navigator.clipboard.writeText (HTTPS / localhost)
//   - Path B (fallback): textarea + document.execCommand('copy')
//                         在 HTTP 下也能用; deprecated 但所有主流浏览器仍 support
//   - 任一成功返回 true, 全部失败返回 false (调用方决定如何提示用户)
//
// 不抛异常 — 所有失败路径都被吞, 让调用方根据返回值做 UX 决策.

export async function copyTextToClipboard(text) {
  const value = String(text ?? '')
  if (!value) return false

  // Path A: secure context 下的现代 API.
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(value)
      return true
    } catch {
      // 权限被拒 / page lost focus / 其它 — 降级到 Path B.
    }
  }

  // Path B: textarea + execCommand. 仅当 document 存在时 (浏览器环境).
  if (typeof document === 'undefined') return false

  const ta = document.createElement('textarea')
  ta.value = value
  ta.setAttribute('readonly', '')
  ta.style.position = 'fixed'
  ta.style.left = '-9999px'
  ta.style.top = '0'
  ta.style.opacity = '0'
  document.body.appendChild(ta)
  ta.select()
  let ok = false
  try {
    ok = document.execCommand('copy')
  } catch {
    ok = false
  } finally {
    document.body.removeChild(ta)
  }
  return ok === true
}
