/* 共用 mock 数据：让三套设计在相同数据下横向对比。
   场景：「为中山附小生成 K12 数学知识地图」任务正在运行第 6 步。 */

export const mockRuntime = {
  task: {
    id: 'gen_2026_05_12_a83f',
    title: '为中山附小生成 K12 数学知识地图',
    subtitle: '语义抽取 · 概念聚类 · 关系推理',
    skill: 'ai-knowledge-decomposition',
    model: 'claude-opus-4-7',
    startedAt: '2026-05-12T14:21:08+08:00',
    elapsedMs: 124_300,
    status: 'running',
    progress: 62,
    // model panel 字段 (NGC v3 中心球展开需要)
    temperature: 0.4,
    contextTokens: 16_380,
    contextLimit: 200_000,
    inputTokens: 4_820,
    outputTokens: 16_146,
    estCostUSD: 0.18,
  },

  stats: [
    { label: '输出', value: '4,820', unit: '字', icon: 'terminal', tone: 'accent' },
    { label: '思考', value: '11,326', unit: '字', icon: 'brain',    tone: 'info'   },
    { label: '工具', value: '7 / 7',  unit: '调用', icon: 'wrench', tone: 'success' },
    { label: '追踪', value: '38 / 60', unit: '事件', icon: 'activity', tone: 'warning' },
  ],

  steps: [
    { id: 's1', label: '加载技能与提示词',     status: 'done',     ms: 412   },
    { id: 's2', label: '解析教材目录结构',     status: 'done',     ms: 1_840 },
    { id: 's3', label: '抽取章节级核心概念',   status: 'done',     ms: 12_900 },
    { id: 's4', label: '调用搜索补充权威释义', status: 'done',     ms: 18_220 },
    { id: 's5', label: '聚合同义概念',         status: 'done',     ms: 6_410 },
    { id: 's6', label: '推理前置 / 依赖关系',  status: 'running',  ms: 23_140, progress: 0.45 },
    { id: 's7', label: '生成可视化图谱 JSON',  status: 'pending' },
    { id: 's8', label: '校验与去重',           status: 'pending' },
  ],

  toolCalls: [
    {
      id: 't1', name: 'read_file', icon: 'file-text',
      arg: '人教版数学一上.pdf', status: 'done',
      detail: '提取目录 32 章 · 节点 217 个', ms: 1_240,
    },
    {
      id: 't2', name: 'kb_search', icon: 'search',
      arg: '"加减法" 概念释义', status: 'done',
      detail: '命中 18 段 · 取 top-5', ms: 820,
    },
    {
      id: 't3', name: 'web_search', icon: 'globe',
      arg: '小学数学课程标准 2022', status: 'done',
      detail: '5 个权威来源 · 已校验', ms: 3_140,
    },
    {
      id: 't4', name: 'concept_cluster', icon: 'layers',
      arg: 'embedding · cosine ≥ 0.88', status: 'done',
      detail: '聚类 217 → 184 个独立概念', ms: 6_410,
    },
    {
      id: 't5', name: 'graph_infer', icon: 'git-branch',
      arg: 'depth=3 · directed', status: 'running',
      detail: '正在推理 142 / 184 条前置关系…',
    },
  ],

  events: [
    { t: '14:21:08', kind: 'info',    label: '任务已创建',           detail: 'gen_2026_05_12_a83f' },
    { t: '14:21:09', kind: 'info',    label: '加载技能模板',         detail: 'ai-knowledge-decomposition' },
    { t: '14:21:11', kind: 'info',    label: '附加知识库',           detail: '人教版数学一上.pdf · 3.2MB' },
    { t: '14:21:14', kind: 'tool',    label: 'read_file',            detail: '解析目录 217 个节点' },
    { t: '14:21:21', kind: 'thought', label: '识别章节结构为 6 大主题域' },
    { t: '14:22:03', kind: 'tool',    label: 'kb_search × 12',       detail: '为每个主题召回释义' },
    { t: '14:22:48', kind: 'warn',    label: 'provider_retry',       detail: '上游超时 1 次 · 已自动重试' },
    { t: '14:23:05', kind: 'tool',    label: 'web_search',           detail: '小学数学课程标准 2022' },
    { t: '14:23:32', kind: 'thought', label: '发现"加减互逆"在三版本教材中表述差异，统一为标准术语' },
    { t: '14:24:18', kind: 'tool',    label: 'concept_cluster',      detail: '217 → 184 独立概念' },
    { t: '14:25:02', kind: 'tool',    label: 'graph_infer',          detail: '推理前置 / 依赖关系…' },
  ],

  thoughtStream: `我先把章节按主题域聚合：数与代数、图形与几何、统计与概率、综合实践。
注意到"加法交换律"和"加法结合律"在不同教材里被拆分到不同章节，需要把它们规范化为同一节点的子属性，否则下游图谱会出现孤立点。

下一步推理依赖关系时，要确保「20 以内加减法」作为「100 以内加减法」的强前置；同时让「凑十法」「破十法」挂到「20 以内加减法」下作为策略子节点，而非平行节点 —— 这一点教材编排其实是隐含的，但学生学习路径上必须显式化。`,

  outputStream: `## 已识别核心知识域（6）

1. **数与代数** · 87 节点
2. **图形与几何** · 41 节点
3. **统计与概率** · 18 节点
4. **综合实践** · 12 节点
5. **数学思想方法** · 14 节点
6. **跨学科应用** · 12 节点

## 关系推理中

- 已生成强前置关系：\`142 / 184\`
- 平均出度：\`2.7\`
- 检测到 3 个潜在孤立点，正在合并…`,

  warnings: [
    {
      id: 'w1',
      level: 'warn',
      title: 'provider_retry',
      detail: '上游 14:22:48 超时一次 (8.2s)，已自动重试并成功。建议关注后续是否再次发生。',
      at: '14:22:48',
    },
  ],
};

/* ---- 格式化辅助 ---- */
export function formatElapsed(ms) {
  const total = Math.floor(ms / 1000);
  const m = String(Math.floor(total / 60)).padStart(2, '0');
  const s = String(total % 60).padStart(2, '0');
  return `${m}:${s}`;
}

export const statusLabel = {
  queued:  '排队中',
  running: '运行中',
  done:    '已完成',
  failed:  '已失败',
  pending: '待执行',
};
