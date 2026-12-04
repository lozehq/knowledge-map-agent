// panorama skeleton 按 role/module 整块截断.
//
// 背景 (R5 2026-05-07): 老版本 generation.js 在 agent 总数超 MAX_PANORAMA_AGENTS
// 时直接 agentJobs.length=18 切尾, 同时把 role.agentNames 里多出的名字 filter 掉.
// 这导致后段 role 留下 agentNames=[] / agents:[] 空数组, 模板 forEach 不渲染,
// 用户看到 role 标题但内容空白 (share Q7ZuCZatnUUSlhKsP0TGPQ 14 role 中 8 空).
//
// 新策略: 按 module → role 顺序累加, 一旦下一个 role 的 agentNames 长度会让总数
// 超过 max, 就放弃这个 role 整块, 当前 module 后续 role 也不要, 后面 module 整个
// 不出现在 keptSkeleton 里. 用户看到的所有 module/role 都有真实 agent 内容.
//
// edge: 如果第一个 role 自己就有 > max 个 agentName, 退化为切该 role agentNames
// 到 max — 避免返回 0 module 让用户看不到任何东西比有 1 个不完整 role 还糟.
//
// 测试见 frontend/test/panorama-truncate.test.mjs.

/**
 * @typedef {{ id?: string, label?: string, design?: string, method?: string, steps?: string }} AgentDetail
 * @typedef {{ emoji?: string, name?: string, jd?: string, agentNames?: string[], agents?: AgentDetail[] }} PanoRole
 * @typedef {{ id?: string, icon?: string, title?: string, theme?: string, req?: string, roles?: PanoRole[] }} PanoModule
 * @typedef {{ heroTitle?: string, heroSubtitleEn?: string, modules?: PanoModule[] }} PanoSkeleton
 */

/**
 * 把 LLM 输出的 panorama skeleton 按 max 截断, 不留空 agentNames=[].
 *
 * @param {PanoSkeleton} skeleton
 * @param {number} max
 * @returns {{
 *   skeleton: PanoSkeleton,
 *   agentJobs: { mod: PanoModule, role: PanoRole, agentName: string }[],
 *   requested: number,
 *   truncated: number,
 * }}
 */
export function truncateSkeletonByMaxAgents(skeleton, max) {
  // max 防御: NaN / 0 / 负数都退化成 1 (至少跑 1 个 agent, 让用户看到点东西)
  const safeMax = Number.isFinite(Number(max)) && Number(max) > 0 ? Math.floor(Number(max)) : 1;
  const orig = skeleton || {};
  const origModules = Array.isArray(orig.modules) ? orig.modules : [];

  // 算原始请求总数 (不动 skeleton)
  let requested = 0;
  for (const mod of origModules) {
    for (const role of (mod.roles || [])) {
      requested += (role.agentNames || []).length;
    }
  }

  // 没超限: 直接展开 jobs, skeleton 原样返回 (但仍返回新对象避免调用方 mutate).
  if (requested <= safeMax) {
    const jobs = [];
    for (const mod of origModules) {
      for (const role of (mod.roles || [])) {
        for (const name of (role.agentNames || [])) {
          jobs.push({ mod, role, agentName: name });
        }
      }
    }
    return {
      skeleton: { ...orig, modules: origModules.slice() },
      agentJobs: jobs,
      requested,
      truncated: 0,
    };
  }

  // 超限: 按 module/role 顺序累加, 切到 role 整块.
  const keptModules = [];
  const jobs = [];
  let running = 0;

  outer: for (const mod of origModules) {
    const keptRoles = [];
    for (const role of (mod.roles || [])) {
      const names = role.agentNames || [];
      if (names.length === 0) {
        // 空 role 不计入 — 也不保留在 skeleton (没意义).
        continue;
      }

      // edge: 第一个 role 自己就 > safeMax → 切该 role agentNames 到 safeMax,
      // 至少给用户 1 个 module / 1 个 role 的内容看.
      if (jobs.length === 0 && names.length > safeMax) {
        const truncatedNames = names.slice(0, safeMax);
        for (const name of truncatedNames) {
          jobs.push({ mod, role, agentName: name });
        }
        keptRoles.push({ ...role, agentNames: truncatedNames });
        running = safeMax;
        break; // 这个 module 不再加 role
      }

      // 加上这个 role 后会超 max → 这个 role 整块不要, 当前 module 后续 role 也不要.
      if (running + names.length > safeMax) {
        break;
      }

      for (const name of names) {
        jobs.push({ mod, role, agentName: name });
      }
      running += names.length;
      keptRoles.push(role);
    }

    if (keptRoles.length > 0) {
      keptModules.push({ ...mod, roles: keptRoles });
    }
    if (running >= safeMax) {
      break outer;
    }
  }

  return {
    skeleton: { ...orig, modules: keptModules },
    agentJobs: jobs,
    requested,
    truncated: requested - jobs.length,
  };
}
