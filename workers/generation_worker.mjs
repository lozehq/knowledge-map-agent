// 后台异步生成 Node worker.
//
// 协议 (跟 backend/app/services/job_runner.py 对齐):
//   stdin: 一行 JSON, 字段:
//     genId, userId, input, tplType, cfg{sourceIdx, model, fileText},
//     apiBase ('http://127.0.0.1:8091'), authToken (JWT), projectRoot (绝对路径)
//   stdout: 多行 NDJSON 事件, 每行一个 {type, ...} 对象:
//     {type:'step',     text:'正在生成知识地图...'}
//     {type:'content',  chunk:'...'}
//     {type:'think',    chunk:'...'}
//     {type:'progress', contentLen:1234, thinkLen:456}
//     {type:'done',     html:'<!DOCTYPE...>', jsonData:{...}}
//     {type:'error',    message:'...'}
//   exit code: 0 正常结束, 非 0 worker 自身崩溃 (job_runner 会 fallback 标 failed)
//
// 复用前端 frontend/src/services/*.js (ESM, Node 18 直接 import). 只需注入两个 setter:
//   - setApiFetch: 注入一个带 Authorization 的 fetch + apiBase prefix
//   - setTemplateLoader: 用 fs.readFileSync 替代 vite ?raw

import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)

// stdin 一行 JSON 读取 — 不用 readline (太重), 直接 setEncoding+chunked
function readJobInput() {
  return new Promise((resolve, reject) => {
    let buf = ''
    process.stdin.setEncoding('utf-8')
    process.stdin.on('data', (chunk) => { buf += chunk })
    process.stdin.on('end', () => {
      try {
        // worker 输入只可能是单行(job_runner 写一行后 close stdin), 但兼容多行
        const line = buf.trim().split('\n').filter(Boolean)[0] || ''
        if (!line) return reject(new Error('worker stdin 空'))
        resolve(JSON.parse(line))
      } catch (e) {
        reject(new Error(`worker 输入解析失败: ${e.message}`))
      }
    })
    process.stdin.on('error', reject)
  })
}

// NDJSON 单行写出. 主线程 stdout 由 job_runner 逐行 readline 解析.
function emit(event) {
  try {
    process.stdout.write(JSON.stringify(event) + '\n')
  } catch (e) {
    // stdout 写失败(父进程已死), 直接退出
    process.exit(2)
  }
}

function emitAndExit(event, code) {
  try {
    process.stdout.write(JSON.stringify(event) + '\n', () => process.exit(code))
  } catch (e) {
    process.exit(code || 2)
  }
}

async function main() {
  let job
  try {
    job = await readJobInput()
  } catch (e) {
    emit({ type: 'error', message: e.message })
    process.exit(1)
  }
  const { genId, input, tplType, cfg, apiBase, authToken, projectRoot } = job
  if (!genId || !input || !tplType || !cfg || !authToken || !projectRoot) {
    emit({ type: 'error', message: 'worker 输入字段不全' })
    process.exit(1)
  }

  // 动态 import 前端模块 (ESM relative path).
  // 路径: <projectRoot>/frontend/src/services/generation.js
  // 注意: import.meta.resolve 异步且 Node 18 实验性, 用 file:// URL 直接 import.
  const servicesDir = path.join(projectRoot, 'frontend', 'src', 'services')
  const templatesDir = job.templatesDir || path.join(projectRoot, 'frontend', 'src', 'templates')
  const generationUrl = 'file://' + path.join(servicesDir, 'generation.js').replace(/\\/g, '/')
  const apiUrl = 'file://' + path.join(servicesDir, 'genApi.js').replace(/\\/g, '/')
  const tplUrl = 'file://' + path.join(servicesDir, 'genTemplates.js').replace(/\\/g, '/')

  let generationMod, apiMod, tplMod
  try {
    [generationMod, apiMod, tplMod] = await Promise.all([
      import(generationUrl),
      import(apiUrl),
      import(tplUrl),
    ])
  } catch (e) {
    emit({ type: 'error', message: `加载前端模块失败: ${e.message}` })
    process.exit(1)
  }

  // ① 注入 fetch — 给 /api/proxy 调用带上 Authorization + apiBase
  apiMod.setApiFetch(async (url, options = {}) => {
    const headers = new Headers(options.headers || {})
    headers.set('Authorization', `Bearer ${authToken}`)
    return await fetch(url, { ...options, headers })
  }, apiBase)

  // ② 注入模板 loader — 用 fs.readFileSync 替代 vite ?raw
  tplMod.setTemplateLoader((filename) => {
    const fullPath = path.join(templatesDir, filename)
    try {
      return fs.readFileSync(fullPath, 'utf-8')
    } catch (e) {
      emit({ type: 'error', message: `模板文件读取失败 ${filename}: ${e.message}` })
      throw e
    }
  })

  // ③ 钩子转 NDJSON 事件
  const hooks = {
    onStep: (text) => emit({ type: 'step', text: String(text || '') }),
    onContent: (chunk, _full) => emit({ type: 'content', chunk: String(chunk || '') }),
    onThink: (chunk, _full) => emit({ type: 'think', chunk: String(chunk || '') }),
    onProgress: (info) => emit({ type: 'progress', ...info }),
    // R3++ (2026-04-27): 联网工具事件 → 转 NDJSON 给 ResultView 实时显示
    // "🔍 正在搜索: XX" / "📄 正在读取: URL" 等. 不影响生成流程, 仅 UI 反馈.
    // 2026-05-02 (R4): 透传 agentId — orchestrator 路径每 dimension agent 各自
    // 的 tool_call 事件需要 bucket 到 agent_basic/agent_business/... 而非全打 'main'.
    onToolCall: (e) => emit({
      type: 'tool_call',
      name: String(e?.name || ''),
      agentId: String(e?.agentId || 'main'),
      // args 整体 stringify 防 NDJSON 一行被嵌套对象搞乱;
      // job_runner 端原样转发, 前端 ResultView 自己解析.
      args: e?.args ?? {},
    }),
    onToolResult: (e) => emit({
      type: 'tool_result',
      name: String(e?.name || ''),
      ok: !!e?.ok,
      agentId: String(e?.agentId || 'main'),
      // result 不全量回传 — 大对象(如 web_search 返 10 条 + snippet)上 NDJSON 浪费带宽,
      // 用户只关心 "成功 / 失败", 详情在最终 LLM 输出里. 只发一个 summary.
      summary: e?.ok
        ? (typeof e?.result?.result === 'string'
            ? String(e.result.result).slice(0, 80)
            : JSON.stringify(e?.result?.result || {}).slice(0, 120))
        : (e?.result?.error || '').slice(0, 200),
    }),
    onProviderRetry: (e) => emit({
      type: 'provider_retry',
      model: String(e?.model || ''),
      fromSourceIdx: e?.fromSourceIdx ?? null,
      toSourceIdx: e?.toSourceIdx ?? null,
      reason: String(e?.reason || 'unknown'),
      message: String(e?.message || ''),
      attempt: e?.attempt ?? null,
    }),
  }

  function failToolInit(message) {
    if (tplType === 'enterprise') {
      emitAndExit({ type: 'error', message: `企业调查必须启用联网工具: ${message}`.slice(0, 480) }, 1)
      return true
    }
    emit({ type: 'step', text: `${message}, 降级为无工具模式` })
    return false
  }

  // ③.5 R3++ (2026-04-27): 联网工具开关. job.enableTools=true 时拉一次 schemas
  // 注入 cfg.tools, 触发 callOpenAI 多轮 tool loop. 拉失败时降级到无工具模式 (不中断生成).
  let toolSchemas = null
  if (job.enableTools) {
    try {
      const r = await fetch(`${apiBase}/api/tools/schemas?scope=generation`, {
        headers: { Authorization: `Bearer ${authToken}` },
      })
      if (r.ok) {
        const j = await r.json()
        toolSchemas = Array.isArray(j?.schemas) ? j.schemas : null
        if (toolSchemas && toolSchemas.length) {
          emit({
            type: 'step',
            text: `已启用联网工具 (${toolSchemas.length}个: ${(toolSchemas.map(s => s?.function?.name || '?')).join('/')})`,
          })
        } else {
          if (failToolInit('联网工具列表为空')) return
        }
      } else {
        if (failToolInit(`联网工具初始化失败 HTTP ${r.status}`)) return
      }
    } catch (e) {
      if (failToolInit(`联网工具初始化异常 (${e?.message || e})`)) return
    }
  }

  // ④ 调 generate. cfg.tools 注入后 generation.js 内部 callOpenAI 自动走多轮 loop.
  // panorama 模板的 24 个 sub-agent 在 generation.js 里手动剥离 cfg.tools 避免延时爆炸.
  if (toolSchemas && toolSchemas.length) {
    cfg.tools = toolSchemas
    cfg.maxToolRounds = 8
  }
  // R3++ (2026-04-27): Two-Phase Pipeline — generate 函数检测 cfg.tools && cfg.jobId 时走两阶段。
  // 把 worker stdin 收到的 genId 透传给 cfg,Phase 1 据此把 corpus persist 到 evidence 表,
  // Phase 2 据此从 evidence 表拉 corpus dump。
  cfg.jobId = genId

  try {
    const { html, jsonData, tplType: returnedTpl } = await generationMod.generate(
      input, tplType, cfg, hooks,
    )
    emitAndExit({
      type: 'done',
      html: html || '',
      jsonData: jsonData ?? null,
      tplType: returnedTpl || tplType,
    }, 0)
  } catch (e) {
    // 把错误堆栈头部带进 message 给 LLM/用户参考(脱敏长 stack)
    const msg = (e && e.message) ? String(e.message) : String(e)
    emitAndExit({ type: 'error', message: msg.slice(0, 480) }, 1)
  }
}

// SIGTERM handler — job_runner.cancel_job sends SIGTERM. We want the worker
// to emit a final 'error' event so the backend's _run_one_job sees a clean
// "task cancelled" message instead of falling back to "worker 退出 143".
//
// Bug audit (2026-05-02): the prior implementation called process.exit(143)
// immediately after emit(). emit() does process.stdout.write() which is async
// when stdout is a pipe — process.exit() is synchronous and can fire before
// the kernel has drained the pipe, so the final NDJSON line gets truncated.
// Use the write callback to defer exit until the buffer is flushed.
process.on('SIGTERM', () => {
  emitAndExit({ type: 'error', message: '任务被取消' }, 143)
})

main().catch((e) => {
  emitAndExit({ type: 'error', message: `worker 主流程异常: ${e?.message || e}` }, 1)
})
