// 模板 loader — 抽象出 setTemplateLoader 钩子让 Vite (前端) 和 Node (worker) 都能用.
//
// 历史: 旧版用 `import xxx from '../templates/xxx.html?raw'` 的 vite ?raw 虚拟模块,
// build 时把 HTML 内联进 bundle. 但 Node ESM 不认 ?raw — 后台 worker 想 import 这个
// 文件就在解析 ?raw 那一行直接 ERR_MODULE_NOT_FOUND.
//
// R3++ (2026-04-26 续) 解决:
//   - genTemplates.js 不再静态 import ?raw, 把它变成"loader 注册中心"
//   - 前端: main.js 启动时调用 registerViteTemplates(import.meta.glob('../templates/*.html',
//     { query: '?raw', import: 'default', eager: true })) — vite eager glob 把 build-time
//     模板字符串注入进来, 跟旧版行为字节级一致
//   - worker: workers/generation_worker.mjs 调用 setTemplateLoader(name => fs.readFile)
//     从磁盘读模板原文 (workers/ 目录跟 frontend/src/templates 同部署, 路径已知)
//
// disclosure 没有外部 HTML 模板 — buildDisclosureHTML 直接拼字符串生成完整页面.

let _customLoader = null

// P0 fix per 2026-04-26: 前端模板装在 globalThis 而不是 module-private let. 因为
// Vite 8 (rolldown) 跨 module 的纯度分析能识别 "registerViteTemplates 只往
// module-private 变量写数据 → 没有可观察副作用 → 整个调用 DCE 掉" 的模式. 实测
// build 出来的 bundle 里 registerViteTemplates(...) 整个消失, 三个 110KB 模板字符串
// 也跟着被丢弃. 改成挂到 globalThis 后, bundler 不敢消除这条赋值 (window 上的
// 字段可能被任何代码读), 模板字符串就被强制保留进 bundle.
const _GLOBAL_KEY = '__KM_TPL_REGISTRY__'
function _getRegistry() {
  if (typeof globalThis === 'undefined') return null
  return globalThis[_GLOBAL_KEY] || null
}

/**
 * 前端调用: 注册 tplType -> HTML 字符串 的映射. 由 main.js 用静态 `?raw` import 装填:
 *   { report: '<!DOCTYPE..>', panorama: '<!DOCTYPE..>', apidoc: '<!DOCTYPE..>' }
 *
 * (历史: 老版本曾传 import.meta.glob 结果(key 是文件路径), 现已改为简单 tplType 字典.
 *  下面 getTemplate 仍兼容老 glob-path key, 防止过渡期 main.js 退回老写法时悄悄没模板.)
 */
export function registerViteTemplates(map) {
  if (typeof globalThis !== 'undefined') {
    globalThis[_GLOBAL_KEY] = map || null
  }
}

/**
 * Worker 调用: 注入一个 (filename) => htmlString 的同步 loader, 替代 vite glob.
 * filename 是相对 frontend/src/templates/ 下的文件名(不含目录).
 */
export function setTemplateLoader(fn) {
  _customLoader = typeof fn === 'function' ? fn : null
}

const _TEMPLATE_FILES = {
  report: 'report-template_1.html',
  panorama: 'template.html',
  apidoc: 'api-docs-template_10.html',
  enterprise: 'enterprise-template.html',
}

export function getTemplate(tplType) {
  const filename = _TEMPLATE_FILES[tplType]
  if (!filename) return null

  // 1) Worker 模式: 注入的 loader 优先 (Node 从 fs 读)
  if (_customLoader) {
    return _customLoader(filename)
  }

  // 2) 前端模式: 走 registerViteTemplates 注册到 globalThis 的字典 (rolldown DCE-safe)
  const reg = _getRegistry()
  if (reg) {
    // 主路径: tplType 直查 (新 main.js 用 {report, panorama, apidoc} 这种 key)
    const direct = reg[tplType]
    if (typeof direct === 'string') return direct
    if (direct && typeof direct.default === 'string') return direct.default

    // 回退路径: 兼容老版本传 glob 结果 (key 是 './templates/xxx.html' 之类)
    const candidates = ['./templates/' + filename, '../templates/' + filename]
    for (const key of candidates) {
      const v = reg[key]
      if (typeof v === 'string') return v
      if (v && typeof v.default === 'string') return v.default
    }
    for (const [k, v] of Object.entries(reg)) {
      if (k.endsWith('/' + filename)) {
        if (typeof v === 'string') return v
        if (v && typeof v.default === 'string') return v.default
      }
    }
  }

  // 兜底: 都没注册时返回 null, 让 generation.js 走 buildFallbackHTML 路径
  // (尾部加日志, 部署时 main.js 没接通 vite glob 会立刻在 console 看到)
  if (typeof console !== 'undefined') {
    console.warn(`[genTemplates] ${tplType} template not loaded — `
      + 'registerViteTemplates() or setTemplateLoader() must be called first')
  }
  return null
}
