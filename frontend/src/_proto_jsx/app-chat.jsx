// =========================================================================
// Chat Page — most complex. Sidebar + Tool timeline + Composer
// (ESM port — RichBlocks now imported as ES module instead of window global)
// =========================================================================
import React, { useState, useEffect, useRef, useMemo, useCallback } from 'react';
import Icon from '../components/Icon.jsx';
import MarkdownView from '../components/MarkdownView.jsx';
import { RichBlocks } from './rich-blocks.jsx';
import {
  buildChatExportPayload,
  downloadHtmlDomSnapshot,
  downloadPngDomSnapshot,
  downloadPngFromSvgPayload,
  downloadTextFile,
  openPrintDomSnapshot,
  openPrintHtml,
  selectExportMessages,
} from '../utils/chatExport.js';

const RESOURCE_TABS = [
  { id: 'all', label: '全部' },
  { id: 'kb', label: '知识库' },
  { id: 'skill', label: '技能' },
];

const DEFAULT_CHAT_MODEL = 'deepseek-v4-pro';

function preferredModel(models) {
  return models.find((m) => String(m?.modelId || m?.id || '').toLowerCase() === DEFAULT_CHAT_MODEL) || models[0];
}

const cls = (...xs) => xs.filter(Boolean).join(' ');

// commit 5b: accept real-data props with mock fallback (same pattern as
// HistoryPage/SkillsPage/KbPage). The wrapper at src/pages/ChatPage.jsx
// supplies real sessions/messages/onSendMessage; without the wrapper the
// proto still demos with its hardcoded mock arrays.
//
// commit 5d: composer dropdown menus (skill/model/KB) also accept props.
// KB selection state is lifted to the wrapper because send() needs to read
// the current set; proto signals toggles via onToggleKb. Without props, the
// proto falls back to internal useState so standalone preview still works.
//
// commit 5f: chat session ops — sidebar's rename + delete dialogs.
//   onRenameSession(id, newTitle) — wrapper PUT /api/chat/sessions/:id; should
//                                   refetch the sessions list on success.
//   onDeleteSession(id)            — wrapper DELETE /api/chat/sessions/:id; if
//                                   the deleted session is currently active,
//                                   wrapper navigates to /chat/new before
//                                   refetching to avoid 404 on the detail GET.
//   Both are optional — when undefined the modal closes without backend hit
//   (standalone demo: rename/delete are pure UI no-ops on mock data).

function ThrottledMarkdownView({ content, className }) {
  const [renderedContent, setRenderedContent] = useState(content || '');
  useEffect(() => {
    const timer = window.setTimeout(() => setRenderedContent(content), 80);
    return () => window.clearTimeout(timer);
  }, [content]);
  return <MarkdownView content={renderedContent || ''} className={className} />;
}

export const ChatPage = ({
  navigate, sessionId, layout = 'classic',
  sessions: sessionsProp,        // [{id, title, updatedAt, ...}]
  messages: messagesProp,        // [{id, role, content/text, ...}]
  onSendMessage,                 // (text, opts) => void
  sending = false,               // bool — disable composer while streaming
  streamingText = '',            // live assistant chunk being appended
  streamingReasoning = '',
  streamingTools = [],
  streamWarnings = [],
  streamError = '',
  initialSkillId = '',
  skills: skillsProp,            // [{id, name, desc}]    — composer skill menu
  models: modelsProp,            // [{id, name, sub}]     — composer model menu
  modelsLoading = false,
  modelsError = null,
  kbsList: kbsProp,              // [{id, name, docs}]    — composer kb menu options
  kbDocuments = {},
  selectedKbIds: selectedKbIdsProp, // string[] — wrapper-controlled selection
  selectedKbDocKeys: selectedKbDocKeysProp = [],
  onToggleKb,                    // (kbId) => void — wrapper updates state
  onToggleKbDoc,
  pendingFiles = [],
  onAttachFiles,
  onRemovePendingFile,
  onRenameSession,               // (id, newTitle) => Promise — commit 5f
  onDeleteSession,               // (id) => Promise          — commit 5f
  onArchiveSession,              // (id) => Promise — commit 5h Phase 2
                                 // POST /api/chat/sessions/:id/archive (soft-delete)
  onRegenerate,                  // (messageId) => void — retry last assistant response
  onFeedback,                    // (messageId, type:'positive'|'negative', category?) => void
  onEditResend,                  // (messageId, newText) => void — edit user msg and fork
  onCancelStreaming,
}) => {
  const isNew = !sessionId || sessionId === 'new';
  const [collapsed, setCollapsed] = useState(false);
  const [search, setSearch] = useState('');
  const [text, setText] = useState('');
  const [selectedSession, setSelectedSession] = useState(sessionId || 'sess-3');
  // commit 5b: when sessionId prop changes (URL navigation), reflect in highlight.
  React.useEffect(() => {
    if (sessionId) setSelectedSession(sessionId);
  }, [sessionId]);
  const [thinkingOpen, setThinkingOpen] = useState({ 'm3': true });
  const [toolDetailsOpen, setToolDetailsOpen] = useState({});
  // Audit fix #N6 (2026-05-05): 长会话内存优化 — thread 超过 200 条时折叠早期消息。
  // 不引入 react-window/virtuoso 是因为消息高度可变 (text + tool cards + 图像),
  // window 虚拟化测高复杂; 用户实际用例里"看历史"是低频操作, fold 模式简单稳。
  const [historyExpanded, setHistoryExpanded] = useState(false);
  const [showResourceMenu, setShowResourceMenu] = useState(false);
  const [showExportMenu, setShowExportMenu] = useState(false);
  const [exportSelectionMode, setExportSelectionMode] = useState(false);
  const [selectedExportIds, setSelectedExportIds] = useState(() => new Set());
  const [selectedSkill, setSelectedSkill] = useState(null);
  const skillTouchedRef = useRef(false);
  const [selectedModel, setSelectedModel] = useState(null);
  const [showModelMenu, setShowModelMenu] = useState(false);
  const [webEnabled, setWebEnabled] = useState(true);
  const [feedbackOpenId, setFeedbackOpenId] = useState(null);
  const [feedbackStatus, setFeedbackStatus] = useState({});
  const [editingMessage, setEditingMessage] = useState(null);
  const [editingText, setEditingText] = useState('');
  const fileInputRef = useRef(null);
  const textareaRef = useRef(null);
  const chatMessagesRef = useRef(null);
  const composerHasInput = text.trim().length > 0 || pendingFiles.some((f) => f?.type !== 'loading' && f?.type !== 'error');

  const sessions = sessionsProp ?? [
    { id: 'sess-3', title: '智能制造质检系统方案设计',  time: '刚刚',     bucket: 'today', pinned: true,  preview: '正在生成实施方案…', running: true },
    { id: 'sess-2', title: '客户分群增长策略分析',     time: '2 小时前', bucket: 'today',                  preview: '已基于 RFM 模型完成…' },
    { id: 'sess-1', title: '内部知识库技术选型对比',   time: '昨天',     bucket: 'week',                   preview: '推荐方案：Weaviate + LangChain' },
    { id: 'sess-old-1', title: '工业 IoT 数据采集架构', time: '3 天前',  bucket: 'week',                   preview: '完整架构图与设备列表' },
    { id: 'sess-old-2', title: 'PPT 自动生成功能调研',  time: '上周',    bucket: 'older',                  preview: '基于 python-pptx 与模板…' },
    { id: 'sess-old-3', title: 'AI 客服意图识别',        time: '4 月 12 日', bucket: 'older',              preview: '准确率达 92%' },
  ];

  const filtered = sessions.filter(s => !search || s.title.includes(search));
  const groups = [
    { key: 'today', label: '今日',   items: filtered.filter(s => s.bucket === 'today') },
    { key: 'week',  label: '过去 7 天', items: filtered.filter(s => s.bucket === 'week') },
    { key: 'older', label: '更早',   items: filtered.filter(s => s.bucket === 'older') },
  ];

  // Keyboard shortcuts
  React.useEffect(() => {
    const handler = (e) => {
      const cmd = e.metaKey || e.ctrlKey;
      const target = e.target;
      const inField = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA');
      if (cmd && e.key.toLowerCase() === 'n' && !inField) {
        e.preventDefault();
        navigate('/chat/new');
      }
      if (cmd && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setShowResourceMenu(o => !o);
      }
      if (e.key === 'Escape') {
        setRenameSession(null);
        setDeleteSession(null);
        setShowResourceMenu(false);
        setShowExportMenu(false);
      }
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, [navigate]);

  // Dialog state
  const [renameSession, setRenameSession] = useState(null);
  const [renameValue, setRenameValue] = useState('');
  const [deleteSession, setDeleteSession] = useState(null);

  // commit 5f: in-flight flags for the async backend calls. Without these
  // the user can spam the modal's primary button before the PUT/DELETE
  // resolves, producing duplicate writes (rename) or 404-after-success
  // (delete). The button uses { disabled: savingRename } to gate clicks
  // and the modal is only closed AFTER the promise settles.
  const [savingRename, setSavingRename] = useState(false);
  const [deletingSession, setDeletingSession] = useState(false);
  const [copyStatus, setCopyStatus] = useState('');
  const [stickToBottom, setStickToBottom] = useState(true);
  const [showScrollBottom, setShowScrollBottom] = useState(false);

  const copyMessageText = useCallback(async (value) => {
    const body = String(value || '');
    if (!body) return;
    let ok = false;
    try {
      await navigator.clipboard.writeText(body);
      ok = true;
    } catch {
      const ta = document.createElement('textarea');
      ta.value = body;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try { ok = document.execCommand('copy'); } catch { ok = false; }
      document.body.removeChild(ta);
    }
    setCopyStatus(ok ? '已复制到剪贴板' : '复制失败，请手动选择文本复制');
    window.setTimeout(() => setCopyStatus(''), 1800);
  }, []);

  const editMessageText = useCallback((value) => {
    setText(String(value || ''));
    requestAnimationFrame(() => textareaRef.current?.focus());
  }, []);

  const scrollToChatBottom = useCallback(() => {
    const el = chatMessagesRef.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
    setStickToBottom(true);
    setShowScrollBottom(false);
  }, []);

  const handleChatScroll = useCallback(() => {
    const el = chatMessagesRef.current;
    if (!el) return;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 96;
    setShowScrollBottom(!nearBottom);
    // 用户/程序滚到底部 → 自动恢复粘附；离开底部不在这里关粘附,
    // 否则流式 scrollHeight 抖动会误关,导致按钮永久显示。粘附关闭仅由
    // 下方 handleChatUserScroll (wheel/touch) 显式触发。
    if (nearBottom) setStickToBottom(true);
  }, []);

  // 仅当用户主动滚轮 / 触摸滚动时,才认为他想"离开底部"。这是与流式自动追加
  // 内容(scrollHeight 增长)的关键区分点。
  const handleChatUserScroll = useCallback(() => {
    const el = chatMessagesRef.current;
    if (!el) return;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 96;
    if (!nearBottom) setStickToBottom(false);
  }, []);

  // 用户每次发起新一轮发送时(sending: false → true)强制重置粘附 +
  // 隐藏按钮 — 否则"翻历史 → 发送 → 看不到回复"。参考备份版 ChatView.vue 的
  // sticky re-arm 行为。
  useEffect(() => {
    if (!sending) return;
    setStickToBottom(true);
    setShowScrollBottom(false);
  }, [sending]);


  const commitRename = async () => {
    if (!renameSession || savingRename) return;
    const next = renameValue.trim();
    if (!next) return;
    // Skip the round-trip if the title is identical — prevents a useless PUT
    // that would still bump updated_at and re-sort the sidebar for nothing.
    if (next === (renameSession.title || '')) {
      setRenameSession(null);
      return;
    }
    setSavingRename(true);
    try {
      if (onRenameSession) await onRenameSession(renameSession.id, next);
      setRenameSession(null);
    } catch (e) {
      /* keep modal open so user can fix and retry; wrapper alerts the reason */
    } finally {
      setSavingRename(false);
    }
  };

  const commitDelete = async () => {
    if (!deleteSession || deletingSession) return;
    setDeletingSession(true);
    try {
      if (onDeleteSession) await onDeleteSession(deleteSession.id);
      setDeleteSession(null);
    } catch (e) {
      /* keep modal open; wrapper alerts the reason */
    } finally {
      setDeletingSession(false);
    }
  };

  const messages = messagesProp ?? [
    { id: 'm1', role: 'user', text: '帮我分析一下面向制造业的 AI 质检系统，从数据采集到模型部署的完整方案。', files: ['客户调研_2026Q1.pdf'] },
    { id: 'm2', role: 'assistant',
      think: '用户希望获得一套完整的工业 AI 质检方案。我需要：\n1. 拆解为数据采集、模型训练、部署、运维四个环节；\n2. 调用搜索工具补充最新行业数据；\n3. 综合参考文档中的客户调研结论。',
      tools: [
        { id: 't1', kind: 'web_search', label: '联网搜索', status: 'done', detail: 'AI 质检 制造业 2026 趋势', total: 5, done: 5, fail: 0,
          results: [
            { title: '中国工业视觉检测市场报告 2026', url: 'qbsoft.com.cn/report/2026', snippet: '2026 年市场规模预计达 480 亿元，年增长率 28.4%…' },
            { title: 'AI 质检在汽车零部件中的应用', url: 'autotech.cn/papers/qc-ai', snippet: '基于 YOLO-v9 的缺陷识别准确率提升至 99.2%…' },
            { title: '富士康 AI 质检升级案例', url: 'foxconn.com/cases', snippet: '部署 AI 质检后人工成本下降 67%，漏检率降低 89%…' },
          ]
        },
        { id: 't2', kind: 'wechat_search', label: '公众号检索', status: 'done', detail: '工业视觉 AI', total: 3, done: 3, fail: 0 },
        { id: 't3', kind: 'fetch_url', label: '网页抓取', status: 'done', detail: 'qbsoft.com.cn/report/2026', total: 1, done: 1, fail: 0 },
        { id: 't4', kind: 'list_skills', label: '技能查询', status: 'done', detail: 'industry-analyst', total: 1, done: 1, fail: 0 },
      ],
      text: '基于行业数据与你提供的客户调研，我整理了制造业 AI 质检系统的完整方案：\n\n**1. 数据采集层**\n· 工业相机阵列（建议 5MP+ 分辨率，60fps）\n· 多角度光源同步控制（环形 + 同轴 + 暗场）\n· 实时图像传输（GigE Vision / USB3）\n\n**2. 模型训练层**\n· 基础模型：YOLO-v9 / RT-DETR\n· 数据增强：Albumentations + 合成缺陷生成\n· 训练框架：PyTorch + DDP 分布式\n\n**3. 部署与推理**\n· 边缘端：NVIDIA Jetson Orin（≤30ms 单帧）\n· 模型量化：FP16 + TensorRT\n· 多机协同：Triton Inference Server\n\n**4. 运维与迭代**\n· 误检自动回流标注\n· A/B 灰度发布\n· 月度模型重训',
      meta: { tokens_in: 3420, tokens_out: 847, cost: 0.043, time: '14.2s' }
    },
    { id: 'm3', role: 'user', text: '能否进一步对比 YOLO-v9 与 RT-DETR 在小目标缺陷检测上的差异？' },
    { id: 'm4', role: 'assistant',
      think: '正在比较两个模型在小目标场景的差异…',
      tools: [
        { id: 't5', kind: 'web_search', label: '联网搜索', status: 'running', detail: 'YOLO-v9 RT-DETR 小目标检测', total: 3, done: 1, fail: 0 },
      ],
      text: '正在对比 YOLO-v9 与 RT-DETR 在小目标缺陷场景的表现…',
      streaming: true,
    },
    { id: 'm5', role: 'user', text: '查一下湖南省最新的 AI 产业扶持政策。' },
    { id: 'm6', role: 'assistant',
      tools: [
        { id: 't6', kind: 'web_search', label: '联网搜索', status: 'done', detail: '湖南 AI 政策 2025 2026', total: 6, done: 6, fail: 0 },
        { id: 't7', kind: 'fetch_url',  label: '原文抓取', status: 'done', detail: 'hunan.gov.cn / changsha.gov.cn / zhuzhou.gov.cn', total: 4, done: 3, fail: 1 },
        { id: 't8', kind: 'kb_query',   label: '知识库检索', status: 'done', detail: '内部·政策归档库', total: 12, done: 12, fail: 0 },
      ],
      blocks: [
        // ========== TL;DR ==========
        {
          type: 'tldr',
          points: [
            '湖南省 AI 政策核心文件为 **《人工智能+行动实施方案》(2025-10-27)**，截至 2026Q1 处于 ==有效期== 内',
            '省级 5 大补贴池已开放申报，单项目年度上限可达 ==1500 万元==（关键技术平台）',
            '长沙 / 株洲 / 湘潭三市已发布补充政策，制造业 AI 质检企业可叠加领取 [2]',
          ],
        },
        // ========== 关键数字矩阵 ==========
        {
          type: 'dataMatrix',
          items: [
            { value: '5', unit: '项', label: '省级核心补贴', icon: 'gift', tone: 'accent' },
            { value: '1500', unit: '万', label: '单项目最高补贴', icon: 'dollar-sign', tone: 'success', delta: '+50% YoY' },
            { value: '1', unit: '亿', label: '算力券年度总池', icon: 'zap', tone: 'info' },
            { value: '12', unit: '市', label: '配套补充政策', icon: 'map', tone: 'default', delta: '+3' },
          ],
        },
        // ========== TOC ==========
        {
          type: 'toc',
          items: [
            { text: '省级核心补贴与奖励汇总',     anchor: 'sec-1', level: 1, note: '截至 2026/5' },
            { text: '地市级补充政策对比',         anchor: 'sec-2', level: 1 },
            { text: '申报路径与时间线',           anchor: 'sec-3', level: 1 },
            { text: '风险提示 & 注意事项',        anchor: 'sec-4', level: 1 },
          ],
        },
        // ========== 政策概要 ==========
        { type: 'p', text: '根据已检索和深读的官方政策文件，湖南省当前的人工智能政策以 **《湖南省贯彻落实国务院"人工智能+"行动的实施方案》(2025年10月27日发布)** 为核心，配套 **《湖南省人工智能产业发展三年行动计划(2024-2026年)》** 等文件，形成一套==含金量较高的支持体系==。 [1]' },

        // ========== 引文块（quote 政策原文） ==========
        {
          type: 'quote',
          text: '"对企业购买算力服务的费用按年度总支出的不超过 30% 给予补贴，单家企业年度补贴上限 1000 万元，全省年度总额度 1 亿元。"',
          cite: '《湖南省"人工智能+"十大支持措施》第 1 条',
          url: 'https://www.hunan.gov.cn/policy/2025-10-27-ai-action.html',
        },

        // ========== 一级标题 1 ==========
        { type: 'h2', anchor: 'sec-1', text: '一、省级核心补贴与奖励汇总' },

        // ========== 表格 ==========
        {
          type: 'table',
          title: '5 大补贴类别 · 申报指南',
          cols: ['类别', '支持方式', '金额上限', '申报要点', '依据', '原文'],
          rows: [
            ['算力券',          '按支出 ≤30% 补贴', '≤1000 万 / 年', '企业购买算力服务，全省总池 1 亿', '十大措施第 1 条', '{原文 https://hunan.gov.cn/policy/2025-10-27-ai-action.html}'],
            ['高质量数据集',    '按投资 ≤20% 奖励', '≤100 万',       '用于大模型训练 / 验证',          '第 2 条',         '{同上 https://hunan.gov.cn/policy/2025-10-27-ai-action.html}'],
            ['关键技术平台',    '500 万 × 3 年',    '3 年 1500 万',  '需获批国家级科技创新平台',         '第 3 条',         '{同上 https://hunan.gov.cn/policy/2025-10-27-ai-action.html}'],
            ['垂类大模型研发',  '按投资 ≤20% 奖励', '≤100 万',       '面向制造 / 医疗 / 文旅领域',       '第 4 条',         '{同上 https://hunan.gov.cn/policy/2025-10-27-ai-action.html}'],
            ['场景应用示范',    '一次性奖励',       '≤200 万',       '降本 / 提效 ≥15% 可量化成效',     '湘工信 Y 号',      '{原文 https://hunan.gov.cn/policy/changsha-ai-demo.html}'],
          ],
        },

        // ========== Callout ==========
        {
          type: 'callout', tone: 'warn',
          title: '叠加申报限制',
          text: '上述金额为单项目 / 单年度上限，==同一企业同一项目不重复支持==。最终以正式申报指南为准。',
        },

        // ========== 一级标题 2 ==========
        { type: 'h2', anchor: 'sec-2', text: '二、地市级补充政策对比' },

        // ========== Tabs（按城市切换） ==========
        {
          type: 'tabs',
          tabs: [
            {
              label: '长沙', icon: 'map-pin', count: 4,
              blocks: [
                { type: 'kv', items: [
                  { icon: 'building', label: '主管部门',      value: '长沙市工信局' },
                  { icon: 'gift',     label: '总部落户奖励',  value: '一次性 ≤500 万 [1]', tone: 'accent' },
                  { icon: 'users',    label: '人才补贴',      value: '硕士 / 博士落户 8万 / 15万', tone: 'success' },
                  { icon: 'calendar', label: '申报窗口',      value: '每季度首月（==下次：7月==）' },
                ]},
                { type: 'p', text: '长沙是全省 AI 政策 ==力度最大== 的城市，天心区与岳麓区另有园区配套租金减免（首年 100% 免租）。' },
              ],
            },
            {
              label: '株洲', icon: 'map-pin', count: 3,
              blocks: [
                { type: 'kv', items: [
                  { icon: 'factory',   label: '主管部门',     value: '株洲市经信局' },
                  { icon: 'cpu',       label: '工业 AI 改造', value: '设备投入 15% 补贴, ≤80 万 [2]', tone: 'accent' },
                  { icon: 'check',     label: '适用领域',     value: '工业质检 / IoT / 装备制造' },
                ]},
                { type: 'callout', tone: 'tip', icon: 'lightbulb', text: '株洲对 ==制造业 AI 质检== 项目特别友好，可与省级算力券叠加申领。' },
              ],
            },
            {
              label: '湘潭', icon: 'map-pin', count: 2,
              blocks: [
                { type: 'kv', items: [
                  { icon: 'award',  label: '青年创业奖励', value: '获省级 AI 大赛奖项 ≤30 万 [3]' },
                  { icon: 'home',   label: '人才公寓',     value: '免租 3 年 + 购房补贴' },
                ]},
              ],
            },
          ],
        },

        // ========== 一级标题 3 ==========
        { type: 'h2', anchor: 'sec-3', text: '三、申报路径与时间线' },

        // ========== Timeline ==========
        {
          type: 'timeline',
          items: [
            { date: '2026/06/01', title: '准备材料阶段',       text: '收集营业执照、研发投入证明、算力采购合同等，预计 ==2 周==', status: 'done' },
            { date: '2026/06/15', title: '在线提交',           text: '通过 `湘 e 政` 平台提交，需对接 {湖南省政务网 https://zwfw.hunan.gov.cn} 实名认证', status: 'done' },
            { date: '2026/07/10', title: '形式审查',           text: '省工信厅初审，约 ==15 工作日==',  status: 'active' },
            { date: '2026/08/15', title: '专家评审',           text: '通过现场答辩 + 第三方评估', },
            { date: '2026/09/30', title: '公示与拨付',         text: '公示 7 天后 30 天内拨付到账', },
          ],
        },

        // ========== 进度条（申报通过率参考） ==========
        {
          type: 'progress',
          title: '近三年申报通过率（参考）',
          items: [
            { label: '算力券',       value: 78, tone: 'success' },
            { label: '高质量数据集', value: 52, tone: 'accent' },
            { label: '技术平台',     value: 23, tone: 'warn',    unit: '%' },
            { label: '垂类大模型',   value: 41, tone: 'accent' },
            { label: '场景示范',     value: 64, tone: 'success' },
          ],
        },

        // ========== 对比块（YOLO-v9 vs RT-DETR — 复用前文话题） ==========
        {
          type: 'compare',
          a: { title: '自主申报', icon: 'user', tag: '免费' },
          b: { title: '委托代办', icon: 'briefcase', tag: '5–8% 服务费' },
          rows: [
            { axis: '准备时间', a: '2–4 周',         b: '1 周',                  winner: 'b' },
            { axis: '通过率',   a: '约 45%',          b: '约 78% [4]',            winner: 'b' },
            { axis: '成本',     a: '0',              b: '获奖金额的 5–8%',        winner: 'a' },
            { axis: '材料准确性', a: '依赖企业自审', b: '专业团队 ==零退件==',   winner: 'b' },
          ],
        },

        // ========== 代码块（示例：申报材料 JSON） ==========
        {
          type: 'code',
          files: [{ name: 'application.json', icon: 'file-text' }],
          code: `{
  "company": "长沙智造科技有限公司",
  "category": "算力券",
  "amount_cny": 8400000,
  "compute_hours": 142000,
  "vendor": "华为云 / 阿里云",
  "evidence_files": [
    "invoice_2025_q4.pdf",
    "compute_log.csv",
    "rd_investment_audit.pdf"
  ]
}`,
        },

        // ========== Collapse（折叠详情） ==========
        {
          type: 'collapse',
          title: '完整申报材料清单（点击展开）',
          note: '共 12 项',
          blocks: [
            { type: 'bullet', text: '营业执照副本（加盖公章彩色扫描件）' },
            { type: 'bullet', text: '上一年度审计报告 + 研发投入专项审计' },
            { type: 'bullet', text: '算力采购合同 + 增值税专用发票' },
            { type: 'bullet', text: '研发人员社保缴纳证明（近 6 个月）' },
            { type: 'bullet', text: '知识产权证明（专利 / 软著 / 标准）' },
            { type: 'bullet', text: '其他 6 项详见 {申报指南附件 https://hunan.gov.cn/guide.pdf}' },
          ],
        },

        // ========== 一级标题 4 ==========
        { type: 'h2', anchor: 'sec-4', text: '四、风险提示 & 注意事项' },

        // ========== 多种 Callout 展示 ==========
        { type: 'callout', tone: 'danger',  icon: 'shield-alert', title: '骗补红线', text: '虚开算力发票、伪造合同将==列入失信名单 5 年==，已有 2 家企业被通报 [4]' },
        { type: 'callout', tone: 'success', icon: 'check-circle', title: '已验证可叠加', text: '省级算力券 + 株洲市工业改造补贴 ==可同时申领==，单项目最高 1080 万' },

        // ========== 图片占位（截图） ==========
        {
          type: 'image',
          placeholder: '政策原文截图：《十大支持措施》首页',
          icon: 'file-text',
          aspectRatio: '16/9',
          caption: '来源：湖南省人民政府官网 · 2025-10-27 · OCR 识别置信度 99.2%',
        },

        // ========== 来源（5 条带可信度评级） ==========
        {
          type: 'sources',
          items: [
            { title: '湖南省"人工智能+"行动实施方案',    url: 'https://www.hunan.gov.cn/policy/2025-10-27-ai-action.html', trust: 'high' },
            { title: '长沙市天心区 AI 总部经济政策',     url: 'https://www.changsha.gov.cn/policy/tianxin-ai.html', trust: 'high' },
            { title: '株洲市芦淞区工业改造扶持办法',     url: 'https://www.zhuzhou.gov.cn/policy/lusong-ind.html', trust: 'high' },
            { title: '湘潭市青年创业人才计划',           url: 'https://www.xiangtan.gov.cn/policy/youth.html', trust: 'mid' },
            { title: '湖南 AI 政策骗补案件通报（红网）',  url: 'https://hn.rednet.cn/news/2026/03/15/ai-fraud.html', trust: 'mid' },
          ],
        },

        // ========== 追问建议 ==========
        {
          type: 'suggestions',
          items: [
            '帮我对比湖南、广东、浙江三省的 AI 政策力度',
            '我们公司符合算力券申报条件吗？需要哪些材料？',
            '生成一份针对株洲市补贴的完整申报书草稿',
          ],
        },
      ],
      meta: { tokens_in: 8640, tokens_out: 2150, cost: 0.108, time: '23.7s' }
    },
  ];


  const currentSessionTitle = useMemo(() => {
    if (isNew) return '新对话';
    return sessions.find((s) => String(s.id) === String(sessionId || selectedSession))?.title || '聊天记录';
  }, [isNew, sessions, sessionId, selectedSession]);


  // Auto-scroll: 用定时器节流代替每个 chunk 都 scrollTop，避免流式输出时
  // DOM 高度频繁变化导致界面上下闪跳。只在新消息入库时立即滚，流式期间
  // 每 150ms 最多滚一次。
  const scrollTickRef = useRef(null);
  useEffect(() => {
    if (!stickToBottom) return;
    const el = chatMessagesRef.current;
    if (!el) return;
    requestAnimationFrame(() => { el.scrollTop = el.scrollHeight; });
  }, [messages.length, stickToBottom]);

  useEffect(() => {
    if (!stickToBottom) return;
    if (scrollTickRef.current) return; // 节流中，跳过
    scrollTickRef.current = window.setTimeout(() => {
      scrollTickRef.current = null;
      const el = chatMessagesRef.current;
      if (!el) return;
      el.scrollTop = el.scrollHeight;
    }, 150);
  }, [streamingText, streamingReasoning, streamingTools.length, stickToBottom]);

  useEffect(() => {
    return () => { if (scrollTickRef.current) window.clearTimeout(scrollTickRef.current); };
  }, []);

  const exportableMessages = useMemo(() => (
    selectExportMessages(messages, selectedExportIds, exportSelectionMode)
  ), [messages, selectedExportIds, exportSelectionMode]);

  const toggleExportMessage = useCallback((id) => {
    setSelectedExportIds((prev) => {
      const next = new Set(prev);
      const key = String(id);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);

  const enterExportSelection = useCallback(() => {
    setExportSelectionMode(true);
    setSelectedExportIds(new Set((historyExpanded ? messages : messages.slice(-200)).map((m) => String(m.id))));
    setShowExportMenu(false);
  }, [historyExpanded, messages]);

  const clearExportSelection = useCallback(() => {
    setExportSelectionMode(false);
    setSelectedExportIds(new Set());
  }, []);

  const handleExportChat = useCallback(async (format) => {
    const picked = exportSelectionMode ? exportableMessages : messages;
    if (!picked.length) {
      setCopyStatus('没有可导出的聊天记录');
      window.setTimeout(() => setCopyStatus(''), 1800);
      return;
    }
    const payload = buildChatExportPayload({
      title: currentSessionTitle,
      messages: picked,
      format,
      exportedAt: new Date().toISOString(),
    });
    if (format === 'html') {
      const rendered = downloadHtmlDomSnapshot({
        title: currentSessionTitle,
        sourceNode: chatMessagesRef.current,
        selectedIds: exportSelectionMode ? selectedExportIds : undefined,
      });
      if (!rendered) downloadTextFile(payload);
    } else if (payload.openInPrintWindow) {
      const printed = openPrintDomSnapshot({
        title: currentSessionTitle,
        sourceNode: chatMessagesRef.current,
        selectedIds: exportSelectionMode ? selectedExportIds : undefined,
      });
      if (!printed) openPrintHtml(payload);
    }
    else if (payload.renderToPng) {
      const rendered = await downloadPngDomSnapshot({
        title: currentSessionTitle,
        sourceNode: chatMessagesRef.current,
        selectedIds: exportSelectionMode ? selectedExportIds : undefined,
      });
      if (!rendered) await downloadPngFromSvgPayload(payload);
    }
    else downloadTextFile(payload);
    setShowExportMenu(false);
  }, [currentSessionTitle, exportSelectionMode, exportableMessages, messages, selectedExportIds]);

  const skills = skillsProp ?? [
    { id: 'industry-analyst', name: '行业分析师',  desc: '深度行业研究 + 数据驱动洞察' },
    { id: 'tech-architect',   name: '技术架构师',  desc: '架构设计 / 选型 / 性能优化' },
    { id: 'pm-strategist',    name: '产品策略',    desc: '产品定位与路线图规划' },
    { id: 'data-analyst',     name: '数据分析',    desc: '统计建模 + 可视化' },
  ];
  React.useEffect(() => {
    if (!skills.length) {
      setSelectedSkill(null);
      return;
    }
    setSelectedSkill((current) => {
      if (initialSkillId) {
        const matched = skills.find((s) => s.id === initialSkillId);
        if (matched) return { id: matched.id, name: matched.name };
      }
      if (current && skills.some((s) => s.id === current.id)) return current;
      if (skillTouchedRef.current) return current;
      return { id: skills[0].id, name: skills[0].name };
    });
  }, [initialSkillId, skills]);
  const models = modelsProp ?? [
    { id: 'Pro/zai-org/GLM-5.1', modelId: 'Pro/zai-org/GLM-5.1', name: 'Pro/zai-org/GLM-5.1', sub: 'SiliconFlow', group: 'SiliconFlow', sourceIdx: 0 },
    { id: 'deepseek-ai/DeepSeek-V4-Flash', modelId: 'deepseek-ai/DeepSeek-V4-Flash', name: 'deepseek-ai/DeepSeek-V4-Flash', sub: 'SiliconFlow', group: 'SiliconFlow', sourceIdx: 0 },
    { id: 'Pro/moonshotai/Kimi-K2.6', modelId: 'Pro/moonshotai/Kimi-K2.6', name: 'Pro/moonshotai/Kimi-K2.6', sub: 'SiliconFlow', group: 'SiliconFlow', sourceIdx: 0 },
  ];
  const modelsReady = models.length > 0 && !modelsLoading && !modelsError;
  const canSend = composerHasInput && modelsReady;
  React.useEffect(() => {
    if (!models.length) return;
    setSelectedModel((current) => {
      if (current && models.some((m) => m.id === current.id && (m.sourceIdx ?? 0) === (current.sourceIdx ?? 0))) {
        return current;
      }
      return preferredModel(models);
    });
  }, [models]);
  const selectedModelName = modelsError
    ? '模型加载失败'
    : modelsLoading
      ? '模型加载中'
      : (selectedModel?.name || selectedModel?.modelId || selectedModel?.id || models[0]?.name || '选择模型');
  const headerToolCount = useMemo(
    () => messages.reduce((sum, m) => sum + (Array.isArray(m.tools) ? m.tools.length : 0), 0) + streamingTools.length,
    [messages, streamingTools.length],
  );

  // KB state — when wrapper supplies kbsList + selectedKbIds + onToggleKb,
  // we use those (controlled). Otherwise fall back to internal state for
  // standalone preview. The `selected` boolean is derived from selectedKbIdsProp.
  const [internalKbs, setInternalKbs] = useState([
    { id: 'kb1', name: '内部技术规范',     docs: 248, selected: true },
    { id: 'kb2', name: '客户案例库',        docs: 132, selected: true },
    { id: 'kb3', name: '行业报告归档',     docs: 87,  selected: false },
    { id: 'kb4', name: '产品文档',          docs: 56,  selected: false },
  ]);
  const kbs = kbsProp
    ? kbsProp.map((k) => ({ ...k, documents: kbDocuments[k.id] || k.documents || [], selected: (selectedKbIdsProp || []).includes(k.id) }))
    : internalKbs;
  const toggleKb = (id) => {
    if (onToggleKb) {
      onToggleKb(id);
    } else {
      setInternalKbs((list) => list.map((k) => k.id === id ? { ...k, selected: !k.selected } : k));
    }
  };
  const selectedKbDocKeys = selectedKbDocKeysProp || [];
  const kbCount = kbs.filter((k) => k.selected).length + selectedKbDocKeys.length;
  const resourceItems = [
    { id: 'skill:__none__', value: '__none__', kind: 'skill', group: '技能', name: '不使用技能', desc: '通用对话模式', selected: !selectedSkill },
    ...skills.map((s) => ({
      ...s,
      id: `skill:${s.id}`,
      value: s.id,
      kind: 'skill',
      group: '技能',
      selected: selectedSkill?.id === s.id,
    })),
    ...kbs.map((k) => ({
      ...k,
      id: `kb:${k.id}`,
      value: k.id,
      kind: 'kb',
      group: '知识库',
      desc: k.desc || k.description || (k.docs || k.doc_count || k.chunks ? `${k.docs || k.doc_count || k.chunks} 文档` : ''),
      selected: !!k.selected,
    })),
    ...kbs.flatMap((k) => (k.documents || []).map((doc) => {
      const filename = doc.filename || doc.name || '';
      return {
        id: `kb-doc:${k.id}:${filename}`,
        value: filename,
        kbId: k.id,
        kind: 'kb-doc',
        group: '知识库文件',
        name: filename,
        desc: `${k.name} · 选择单个文件`,
        selected: selectedKbDocKeys.includes(`${k.id}::${filename}`),
        child: true,
      };
    }).filter((it) => it.name)),
  ];

  return (
    <div className={`chat-app ${collapsed ? 'sidebar-collapsed' : ''}`}>
      <div aria-live="polite" style={{ position: 'absolute', width: 1, height: 1, overflow: 'hidden', clip: 'rect(0 0 0 0)' }}>{copyStatus}</div>
      {copyStatus && <div className="chat-copy-toast" role="status">{copyStatus}</div>}
      {/* Sidebar */}
      <aside className="chat-sidebar">
        <div className="chat-sidebar-head">
          <button
            className="chat-brand"
            onClick={() => collapsed ? setCollapsed(false) : navigate('/')}
            title={collapsed ? '展开侧边栏' : '主页'}
          >
            <div className="chat-brand-mark"><Icon name="sparkles" size={14} /></div>
            <span className="chat-brand-name">新视界 Agent</span>
          </button>
          <button className="btn-icon-ghost" onClick={() => setCollapsed(c => !c)} title="收起" aria-label="收起侧边栏">
            <Icon name="panel-left" size={15} />
          </button>
        </div>

        <button className="chat-newbtn" onClick={() => navigate('/chat/new')} title={collapsed ? '新建对话' : undefined}>
          <Icon name="plus" size={14} /> <span>新建对话</span>
          <span className="kbd">⌘ N</span>
        </button>

        <div className="chat-search">
          <Icon name="search" size={13} />
          <input
            placeholder="搜索会话…"
            value={search}
            onChange={e => setSearch(e.target.value)}
          />
        </div>

        <div className="chat-section-label">
          <span>历史会话</span>
          <span className="muted">{filtered.length}</span>
        </div>

        <div className="chat-session-list scroll">
          {filtered.length === 0 && (
            <div className="chat-session-empty">
              <Icon name="search" size={20} />
              <div className="chat-session-empty-text">没有匹配的会话</div>
              <button className="btn-link-mini" onClick={() => setSearch('')}>清除搜索</button>
            </div>
          )}
          {groups.map(g => g.items.length > 0 && (
            <div key={g.key} className="session-group">
              {!collapsed && <div className="session-group-label">{g.label}</div>}
              {g.items.map(s => (
                <div
                  key={s.id}
                  className={`session-item ${selectedSession == s.id ? 'active' : ''}`}
                  onClick={() => {
                    // commit 5b: when wrapped (real router), update the URL
                    // so wrapper's useApi(`/sessions/{id}`) refetches; in
                    // standalone mode, fall back to local state for the
                    // active highlight.
                    if (onSendMessage) {
                      navigate('/chat/' + s.id);
                    } else {
                      setSelectedSession(s.id);
                    }
                  }}
                  title={collapsed ? s.title : undefined}
                >
                  {collapsed ? (
                    <div className="session-item-collapsed">
                      {s.running
                        ? <span className="dot running" />
                        : (s.pinned
                            ? <Icon name="pin" size={13} />
                            : <Icon name="message-square" size={13} />)}
                    </div>
                  ) : (
                    <>
                      <div className="session-item-row">
                        {s.running ? <span className="dot running" /> : (s.pinned ? <Icon name="pin" size={11} /> : <Icon name="message-square" size={11} />)}
                        <span className="session-item-title">{s.title}</span>
                        <span className="session-item-time">{s.time}</span>
                      </div>
                      <div className="session-item-preview">{s.preview}</div>
                      <div className="session-item-actions">
                        <button className="btn-ghost-mini" title="重命名"
                          onClick={(e) => { e.stopPropagation(); setRenameSession(s); setRenameValue(s.title); }}>
                          <Icon name="edit" size={11} />
                        </button>
                        <button className="btn-ghost-mini danger" title="删除"
                          onClick={(e) => { e.stopPropagation(); setDeleteSession(s); }}>
                          <Icon name="trash" size={11} />
                        </button>
                      </div>
                    </>
                  )}
                </div>
              ))}
            </div>
          ))}
        </div>
      </aside>

      {/* Main chat area */}
      <main className="chat-main">
        {/* Floating top-left controls */}
        <div className="chat-topbar-left">
          {collapsed && (
            <button className="btn-icon-ghost" onClick={() => setCollapsed(false)} title="展开会话列表" aria-label="展开会话列表">
              <Icon name="panel-left" size={15} />
            </button>
          )}
          <button className="btn-icon-ghost" onClick={() => navigate('/')} title="主页" aria-label="返回主页">
            <Icon name="home" size={14} />
          </button>
        </div>
        {/* Unified floating header — title + actions in one capsule */}
        <div className="chat-floating-header">
          <div className="chat-floating-header-info">
            <div className="chat-floating-header-title">
              <span className="chat-floating-header-text">{currentSessionTitle}</span>
              {!isNew && <span className="chip running"><span className="dot running" />生成中</span>}
            </div>
            <div className="chat-floating-header-sub">
              {isNew
                ? '配置技能 · 模型 · 知识库后开始'
                : `${selectedModelName} · ${messages.length} 条消息 · ${headerToolCount} 工具调用`}
            </div>
          </div>
          <div className="chat-floating-header-divider" />
          <div className="chat-floating-header-actions">
            <button className="btn-icon-ghost" title="分享" aria-label="分享会话"><Icon name="share" size={14} /></button>
            <div className="chat-export-menu-wrap">
              <button className="btn-icon-ghost" title="导出" aria-label="导出会话" onClick={() => setShowExportMenu((v) => !v)}><Icon name="download" size={14} /></button>
              {showExportMenu && (
                <div className="chat-export-menu">
                  <button onClick={() => handleExportChat('markdown')}><Icon name="file-text" size={13} /> 导出 Markdown</button>
                  <button onClick={() => handleExportChat('html')}><Icon name="file" size={13} /> 导出 HTML 网页</button>
                  <button onClick={() => handleExportChat('pdf-print')}><Icon name="download" size={13} /> 打印 / 保存 PDF</button>
                  <button onClick={() => handleExportChat('png')}><Icon name="image" size={13} /> 导出 PNG 图片</button>
                  <div className="chat-export-menu-sep" />
                  <button onClick={enterExportSelection}><Icon name="check" size={13} /> 选择消息导出</button>
                </div>
              )}
            </div>
            <button className="btn-icon-ghost" title="更多" aria-label="更多操作"><Icon name="more-vertical" size={14} /></button>
          </div>
        </div>

        {exportSelectionMode && (
          <div className="chat-export-selection-bar">
            <div className="chat-export-selection-meta">已选择 {selectedExportIds.size} 条消息</div>
            <div className="chat-export-selection-actions">
              <button className="btn-ghost-mini" onClick={() => setSelectedExportIds(new Set(messages.map((m) => String(m.id))))}>全选</button>
              <button className="btn-ghost-mini" onClick={() => setSelectedExportIds(new Set())}>清空</button>
              <button className="btn-ghost-mini chat-export-selection-primary" onClick={() => handleExportChat('markdown')}>Markdown</button>
              <button className="btn-ghost-mini chat-export-selection-primary" onClick={() => handleExportChat('html')}>HTML</button>
              <button className="btn-ghost-mini chat-export-selection-primary" onClick={() => handleExportChat('pdf-print')}>PDF</button>
              <button className="btn-ghost-mini chat-export-selection-primary" onClick={() => handleExportChat('png')}>PNG</button>
              <button className="btn-ghost-mini" onClick={clearExportSelection}>取消</button>
            </div>
          </div>
        )}

        <div
          className="chat-messages scroll"
          ref={chatMessagesRef}
          onScroll={handleChatScroll}
          onWheel={handleChatUserScroll}
          onTouchMove={handleChatUserScroll}
        >
          <div className={`chat-messages-inner ${isNew ? 'chat-messages-inner-empty' : ''}`}>
            {isNew ? (
              <div className="chat-empty">
                <div className="chat-empty-hero">
                  <div className="chat-empty-mark"><Icon name="sparkles" size={20} /></div>
                  <h1 className="chat-empty-title">开启新对话</h1>
                  <p className="chat-empty-sub">选择技能与知识库，让 Agent 基于你的上下文给出更精准的回答。</p>
                </div>

                <div className="chat-empty-tips">
                  <div className="chat-empty-tip">
                    <span className="kbd">⌘</span><span className="kbd">↵</span>
                    <span>发送</span>
                  </div>
                  <div className="chat-empty-tip">
                    <span className="kbd">⌘</span><span className="kbd">K</span>
                    <span>切换技能</span>
                  </div>
                  <div className="chat-empty-tip">
                    <span className="kbd">⇧</span><span className="kbd">↵</span>
                    <span>换行</span>
                  </div>
                </div>
              </div>
            ) : (<>
              {/* Audit fix #N6 (2026-05-05): 长会话 fold 守卫. 200 条以上时
                  默认只渲染最后 200 条 — 避免 React 重渲染 + 大量 base64 图像
                  撑爆内存。点击 banner 展开全部历史. 用户回到底部就看到"现在",
                  这是 ChatGPT/Claude 桌面版的常见行为. */}
              {!historyExpanded && messages.length > 200 && (
                <button
                  type="button"
                  className="msg-fold-banner"
                  onClick={() => setHistoryExpanded(true)}
                  title="折叠是为了减少长会话内存占用"
                >
                  <Icon name="layers" size={13} />
                  <span>查看更早的 {messages.length - 200} 条消息</span>
                  <Icon name="chevron-down" size={11} />
                </button>
              )}
              {(historyExpanded ? messages : messages.slice(-200)).map(m => m.role === 'user' ? (
              <div key={m.id} data-chat-message-id={String(m.id)} className="msg msg-user fade-in">
                {exportSelectionMode && (
                  <label className="chat-export-select" aria-label="选择这条用户消息导出">
                    <input type="checkbox" checked={selectedExportIds.has(String(m.id))} onChange={() => toggleExportMessage(m.id)} />
                  </label>
                )}
                <div className="msg-user-bubble">
                  <div className="msg-user-text">{m.text}</div>
                  {(m.skillName || Number(m.kbCount) > 0) && (
                    <div className="msg-context-tags">
                      {m.skillName && <span><Icon name="zap" size={10} />{m.skillName}</span>}
                      {Number(m.kbCount) > 0 && <span><Icon name="database" size={10} />{m.kbCount} 个知识库</span>}
                    </div>
                  )}
                  {m.files && (
                    <div className="msg-files">
                      {m.files.map((f, i) => (
                        <div key={i} className="msg-file"><Icon name="file-text" size={12} />{f}</div>
                      ))}
                    </div>
                  )}
                  <div className="msg-actions">
                    <button className="msg-action" title="编辑后重发" aria-label="编辑用户消息后重发" onClick={() => {
                      if (onEditResend) { setEditingMessage(m); setEditingText(m.text || m.content || ''); }
                      else editMessageText(m.text || m.content || '');
                    }}><Icon name="edit" size={11} /> 编辑</button>
                    <button className="msg-action" title="复制" aria-label="复制用户消息" onClick={() => copyMessageText(m.text || m.content || '')}><Icon name="copy" size={11} /> 复制</button>
                  </div>
                </div>
                <div className="msg-avatar user">张</div>
              </div>
            ) : (
              <div key={m.id} data-chat-message-id={String(m.id)} className="msg msg-assistant fade-in">
                {exportSelectionMode && (
                  <label className="chat-export-select" aria-label="选择这条助手消息导出">
                    <input type="checkbox" checked={selectedExportIds.has(String(m.id))} onChange={() => toggleExportMessage(m.id)} />
                  </label>
                )}
                <div className="msg-avatar assistant"><Icon name="sparkles" size={13} /></div>
                <div className="msg-assistant-body">
                  {(m.skillName || Number(m.kbCount) > 0) && (
                    <div className="msg-context-tags">
                      {m.skillName && <span><Icon name="zap" size={10} />{m.skillName}</span>}
                      {Number(m.kbCount) > 0 && <span><Icon name="database" size={10} />{m.kbCount} 个知识库</span>}
                    </div>
                  )}
                  {/* Thinking */}
                  {m.think && (
                    <div className={`msg-thinking ${thinkingOpen[m.id] ? 'open' : ''}`}>
                      <button className="msg-thinking-head" onClick={() => setThinkingOpen(o => ({ ...o, [m.id]: !o[m.id] }))}>
                        <Icon name="brain" size={12} />
                        <span>思考过程</span>
                        <span className="muted mono" style={{ marginLeft: 4 }}>·</span>
                        {/* Audit fix #7 (2026-05-05): 删掉硬编码的 "3.2s",
                            改用真实字符数 — 跟流式版本 (line 786) 行为对齐。
                            如果将来后端能给出实际思考耗时, 再换成 m.thinkDurationMs。 */}
                        <span className="muted">{m.think.length} 字</span>
                        <Icon name={thinkingOpen[m.id] ? 'chevron-down' : 'chevron-right'} size={11} style={{ marginLeft: 'auto' }} />
                      </button>
                      {thinkingOpen[m.id] && (
                        <div className="msg-thinking-body">{m.think}</div>
                      )}
                    </div>
                  )}

                  {/* Tool timeline */}
                  {m.tools && m.tools.length > 0 && (
                    <ToolTimeline tools={m.tools} openMap={toolDetailsOpen} setOpenMap={setToolDetailsOpen} />
                  )}

                  {m.warnings && m.warnings.length > 0 && (
                    <div style={{ display: 'grid', gap: 6, marginBottom: 10 }}>
                      {m.warnings.map((w, i) => (
                        <div key={i} className="login-error">{w}</div>
                      ))}
                    </div>
                  )}

                  {m.errors && m.errors.length > 0 && (
                    <div style={{ display: 'grid', gap: 6, marginBottom: 10 }}>
                      {m.errors.map((err, i) => (
                        <div key={i} className="login-error">流式响应异常：{err}</div>
                      ))}
                    </div>
                  )}

                  {/* Content */}
                  <div className="msg-content">
                    {m.blocks ? (
                      <RichBlocks blocks={m.blocks} />
                    ) : (
                      // commit 5b: when backend returns plain markdown (no
                      // pre-parsed blocks), render via MarkdownView so headers,
                      // tables, fenced code, links all display correctly.
                      // Falls back to a single-paragraph rendering of the
                      // proto's mock-style text when neither blocks nor
                      // markdown content is present.
                      <MarkdownView content={m.text || m.content || ''} className="msg-md" />
                    )}
                    {m.streaming && <span className="msg-cursor" />}
                  </div>

                  {/* Footer */}
                  {!m.streaming && (
                    <>
                      <div className="msg-foot">
                        {m.meta ? (
                          <div className="msg-foot-meta">
                            {m.meta.time && <span><Icon name="clock" size={11} /> {m.meta.time}</span>}
                            {Number(m.meta.tokensUsed) > 0 && <span>· tokens {m.meta.tokensUsed}</span>}
                            {Number.isFinite(Number(m.meta.cost)) && <span>· ${Number(m.meta.cost).toFixed(3)}</span>}
                            {Number(m.meta.usage?.totalLatencyMs) > 0 && <span>· {(Number(m.meta.usage.totalLatencyMs) / 1000).toFixed(1)}s</span>}
                            {m.meta.usage?.model && <span>· {m.meta.usage.model}</span>}
                          </div>
                        ) : <div className="msg-foot-meta muted">已完成</div>}
                        <div className="msg-foot-actions">
                          <button className="btn-ghost-mini" title="复制" aria-label="复制助手消息" onClick={() => copyMessageText(m.text || m.content || '')}><Icon name="copy" size={12} /></button>
                          <button className="btn-ghost-mini" title="重新生成" aria-label="重新生成此回复" onClick={() => onRegenerate?.(m.id)}><Icon name="refresh-cw" size={12} /></button>
                          <button className={`btn-ghost-mini ${feedbackStatus[m.id] === 'positive' ? 'active' : ''}`} title="有帮助" aria-label="标记为有帮助" onClick={() => { onFeedback?.(m.id, 'positive'); setFeedbackStatus((s) => ({ ...s, [m.id]: 'positive' })); setFeedbackOpenId(null); }}><Icon name="thumbs-up" size={12} /></button>
                          <button className={`btn-ghost-mini ${feedbackStatus[m.id] === 'negative' ? 'active' : ''}`} title="没帮助" aria-label="标记为没帮助" onClick={() => { setFeedbackOpenId(feedbackOpenId === m.id ? null : m.id); }}><Icon name="thumbs-down" size={12} /></button>
                        </div>
                      </div>
                      {feedbackOpenId === m.id && (
                        <div className="msg-feedback-form">
                          <span className="msg-feedback-label">问题类型：</span>
                          {['不准确', '不相关', '不完整', '有害内容'].map((cat) => (
                            <button key={cat} className="btn-ghost-mini" onClick={() => { onFeedback?.(m.id, 'negative', cat); setFeedbackStatus((s) => ({ ...s, [m.id]: 'negative' })); setFeedbackOpenId(null); }}>{cat}</button>
                          ))}
                          <button className="btn-ghost-mini" onClick={() => setFeedbackOpenId(null)}><Icon name="x" size={11} /></button>
                        </div>
                      )}
                    </>
                  )}
                </div>
              </div>
            ))}
            </>)}

            {/* commit 5b: streaming assistant bubble — shown while wrapper's
                useSSE / fetch-stream is appending chunks. Disappears when
                the wrapper persists the final assistant message into thread. */}
            {(sending || streamingText || streamingReasoning || streamingTools.length > 0 || streamError) && (
              <div className="msg msg-assistant">
                {/* Audit fix #N+1 (2026-05-06): pulsing avatar 让用户从视觉上立刻知道
                    "模型还活着". 之前流式期间头像是静态的, 慢响应模型 (e.g. R1 在思考)
                    会让人以为系统卡死. 对齐备份 ChatView.vue 的 .pulsing avatar. */}
                <div className="msg-avatar assistant pulsing"><Icon name="sparkles" size={14} /></div>
                <div className="msg-assistant-body">
                  {/* 实时状态行: 执行中 / 正在回复 / 正在思考. 备份 ChatView.vue 的
                      .assistant-status 等价实现, 让用户秒懂模型当前在做什么.
                      判定优先级: 工具 running > 已有正文 > 默认思考 (等 token). */}
                  <div className="msg-status">
                    {streamingTools.some((t) => t.status === 'running') ? (
                      <span>执行中</span>
                    ) : streamingText ? (
                      <span>正在回复</span>
                    ) : (
                      <span>正在思考</span>
                    )}
                    <span className="msg-status-dots" aria-hidden="true"><i /><i /><i /></span>
                  </div>
                  {streamingReasoning && (
                    <div className="msg-thinking open">
                      <button className="msg-thinking-head" type="button">
                        <Icon name="brain" size={12} />
                        <span>深度思考中</span>
                        <span className="muted mono" style={{ marginLeft: 4 }}>·</span>
                        <span className="muted">{streamingReasoning.length} 字</span>
                      </button>
                      {/* 仅展示最后 500 字 — 备份 Vue 版用 thinkContent.slice(-500),
                          意图是让面板高度稳定, 用户看到的是 "正在想的最新内容" 而不是
                          一份越长越乱的全文. max-height:400px 已限制 (pages.css),
                          但截断到 500 字能让滚动条稳定在底部, 视觉更顺. */}
                      <div className="msg-thinking-body">{streamingReasoning.slice(-500)}</div>
                    </div>
                  )}
                  {streamingTools.length > 0 && (
                    <ToolTimeline tools={streamingTools} openMap={toolDetailsOpen} setOpenMap={setToolDetailsOpen} />
                  )}
                  {streamWarnings.length > 0 && (
                    <div style={{ display: 'grid', gap: 6, marginBottom: 10 }}>
                      {streamWarnings.map((w, i) => (
                        <div key={i} className="login-error">{w}</div>
                      ))}
                    </div>
                  )}
                  {streamingText && (
                    <div className="msg-content">
                      <ThrottledMarkdownView content={streamingText} className="msg-md" />
                      <span className="msg-cursor" />
                    </div>
                  )}
                  {streamError && <div className="login-error" style={{ marginTop: 8 }}>{streamError}</div>}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Composer */}
        <div className="chat-composer-wrap">
          {/* 浮动"回到底部"按钮 — 锚在 composer-wrap 顶边,跟随 textarea 高度
              一起浮动。仅当用户离开底部 + 已有消息/正在流式 时显示。 */}
          {!isNew && showScrollBottom && (messages.length > 0 || sending) && (
            <button
              type="button"
              className="chat-scroll-bottom"
              onClick={scrollToChatBottom}
              title="回到底部"
              aria-label="回到底部"
            >
              <Icon name="arrow-down" size={16} />
            </button>
          )}
          <div
            className="chat-composer"
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              const files = Array.from(e.dataTransfer?.files || []);
              if (files.length) {
                e.preventDefault();
                onAttachFiles?.(files);
              }
            }}
          >
            <textarea
              ref={textareaRef}
              className="chat-composer-text"
              aria-label="聊天输入框"
              placeholder={isNew ? '描述你想分析的方案、问题，或粘贴一份资料…' : '继续提问 — 试试 ⌘K 切换技能'}
              value={text}
              onChange={e => setText(e.target.value)}
              onKeyDown={(e) => {
                // commit 5b: Cmd/Ctrl + Enter triggers real send when wrapper
                // supplied onSendMessage; falls through silently otherwise.
                if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
                  e.preventDefault();
                  if (onSendMessage && canSend && !sending) {
                    onSendMessage(text.trim(), { skill: selectedSkill, model: selectedModel, kbs: kbs.filter(k => k.selected), webEnabled, files: pendingFiles });
                    setText('');
                  }
                }
              }}
              onPaste={(e) => {
                const files = Array.from(e.clipboardData?.files || []);
                if (files.length) {
                  e.preventDefault();
                  onAttachFiles?.(files);
                }
              }}
            />
            {pendingFiles.length > 0 && (
              <div className="home-files" style={{ margin: '8px 0 0' }}>
                {pendingFiles.map((f, i) => {
                  const stateClass = f.type === 'error' ? 'error' : f.type === 'loading' ? 'loading' : String(f.type || '').startsWith('image') ? 'image' : 'text';
                  return (
                    <div key={`${f._uid || f.name}-${i}`} className={`file-chip ${stateClass}`}>
                      <Icon name={stateClass === 'image' ? 'image' : stateClass === 'error' ? 'alert-triangle' : stateClass === 'loading' ? 'loader' : 'file-text'} size={12} />
                      <span className="file-chip-name">{f.name}</span>
                      <span className="file-chip-meta">{f.type === 'loading' ? '解析中…' : f.type === 'error' ? f.error : `${Math.ceil((f.size || 0) / 1024)} KB${f.text ? ` · ${f.text.length} 字` : ''}`}</span>
                      <button className="file-chip-x" onClick={() => onRemovePendingFile?.(i)} disabled={sending}>
                        <Icon name="x" size={11} />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
            <div className="chat-composer-bottom">
              <div className="chat-composer-tools">
                <ComposerResourceMenu
                  open={showResourceMenu}
                  setOpen={setShowResourceMenu}
                  trigger={<span className="composer-at">@</span>}
                  tooltip="技能和知识库"
                  items={resourceItems}
                  onSelect={(it) => {
                    if (it.kind === 'skill') {
                      skillTouchedRef.current = true;
                      setSelectedSkill(it.value === '__none__' ? null : { id: it.value, name: it.name });
                    } else if (it.kind === 'kb') {
                      toggleKb(it.value);
                    } else if (it.kind === 'kb-doc') {
                      onToggleKbDoc?.(it.kbId, it.value);
                    }
                  }}
                  iconRender={(it) => <Icon name={it.kind === 'kb' ? 'database' : it.kind === 'kb-doc' ? 'file-text' : 'zap'} size={14} />}
                  showCheck
                  hasSelection={!!selectedSkill || kbCount > 0}
                  emptyText="暂无技能或知识库"
                  ariaLabel="打开技能和知识库选择"
                />
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  style={{ display: 'none' }}
                  accept=".txt,.md,.csv,.json,.xml,.yaml,.yml,.log,.html,.pdf,.docx,.xlsx,.xls,image/png,image/jpeg,image/webp,image/gif,image/bmp"
                  onChange={(e) => {
                    onAttachFiles?.(e.target.files);
                    e.target.value = '';
                  }}
                />
                <div className="composer-tool-wrap">
                  <button
                    className={`composer-tool ${webEnabled ? 'active' : ''}`}
                    onClick={() => setWebEnabled(w => !w)}
                    title="联网工具"
                    aria-label="切换联网工具"
                  >
                    <Icon name="globe" size={13} />
                  </button>
                  <div className="composer-tool-tip" role="tooltip">联网搜索</div>
                </div>
                <div className="composer-attach-wrap">
                  <button className="composer-tool" title="附件" aria-label="添加附件" onClick={() => fileInputRef.current?.click()} disabled={sending}>
                    <Icon name="paperclip" size={13} />
                  </button>
                  <div className="composer-attach-tip" role="tooltip">
                    <div>上传附件（仅识别文字）</div>
                    <div>最多上传 10 个，单个文件最大 50 MB，</div>
                    <div>图片最大 10 MB</div>
                  </div>
                </div>
              </div>
              <div className="chat-composer-send">
                <ComposerMenu
                  open={showModelMenu}
                  setOpen={setShowModelMenu}
                  trigger={(
                    <>
                      <Icon name="cpu" size={13} />
                      <span className="composer-model-name">{selectedModelName}</span>
                      <Icon name="chevron-down" size={11} />
                    </>
                  )}
                  items={models}
                  onSelect={(it) => {
                    setSelectedModel(it);
                    setShowModelMenu(false);
                  }}
                  iconRender={() => <Icon name="cpu" size={14} />}
                  selectedId={selectedModel?.id || models[0]?.id || null}
                  hasSelection={!!selectedModel || modelsReady}
                  emptyText={modelsLoading ? '模型加载中…' : (modelsError ? '模型列表加载失败' : '暂无可用模型')}
                  ariaLabel="选择模型"
                />
                <span className="chat-composer-hint">⌘ ↵ 发送</span>
                <button
                  className="btn btn-primary chat-send-btn"
                  aria-label={sending ? '停止生成' : '发送消息'}
                  disabled={!sending && !canSend}
                  onClick={() => {
                    if (sending) {
                      onCancelStreaming?.();
                      return;
                    }
                    if (onSendMessage && canSend) {
                      onSendMessage(text.trim(), { skill: selectedSkill, model: selectedModel || models[0] || null, kbs: kbs.filter(k => k.selected), webEnabled, files: pendingFiles });
                      setText('');
                    }
                  }}
                >
                  <Icon name={sending ? 'square' : 'arrow-up'} size={15} />
                </button>
              </div>
            </div>
          </div>
        </div>
      </main>

      {/* Rename dialog */}
      {renameSession && (
        <div className="modal-overlay" onClick={() => setRenameSession(null)}>
          <div className="modal" onClick={e => e.stopPropagation()}>
            <div className="modal-head">
              <div className="modal-title"><Icon name="edit" size={14} /> 重命名会话</div>
              <button className="btn-icon-ghost" onClick={() => setRenameSession(null)} disabled={savingRename}>
                <Icon name="x" size={14} />
              </button>
            </div>
            <div className="modal-body">
              <label className="modal-label">会话标题</label>
              <input
                className="input"
                autoFocus
                disabled={savingRename}
                value={renameValue}
                onChange={e => setRenameValue(e.target.value)}
                onKeyDown={e => {
                  if (e.key === 'Enter' && renameValue.trim() && !savingRename) commitRename();
                  if (e.key === 'Escape' && !savingRename) setRenameSession(null);
                }}
              />
              <div className="modal-hint">长度 1–60 个字符 · 标题会在后台同步搜索索引</div>
            </div>
            <div className="modal-foot">
              <button className="btn btn-ghost" onClick={() => setRenameSession(null)} disabled={savingRename}>取消</button>
              <button className="btn btn-primary" disabled={savingRename || !renameValue.trim()} onClick={commitRename}>
                <Icon name="check" size={13} /> {savingRename ? '保存中…' : '保存'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Delete confirm dialog */}
      {deleteSession && (
        <div className="modal-overlay" onClick={() => setDeleteSession(null)}>
          <div className="modal modal-danger" onClick={e => e.stopPropagation()}>
            <div className="modal-head">
              <div className="modal-title"><Icon name="trash" size={14} /> 删除会话</div>
              <button className="btn-icon-ghost" onClick={() => setDeleteSession(null)} disabled={deletingSession}>
                <Icon name="x" size={14} />
              </button>
            </div>
            <div className="modal-body">
              <div className="modal-warn">
                <Icon name="alert-triangle" size={16} />
                <div>
                  <div className="modal-warn-title">确认删除「{deleteSession.title}」？</div>
                  <div className="modal-warn-text">删除后会话记录、附件、生成结果将不可恢复。如果只是想隐藏，请改用归档。</div>
                </div>
              </div>
              {/* commit 5f note: this checkbox is currently decorative — chat
                  sessions and generations live in different tables with no FK,
                  and there's no backend "delete-cascade-to-generations" call.
                  Leaving it here so the UI matches the design spec; can wire
                  later if backend grows a session_id column on generations. */}
              <label className="modal-checkbox">
                <input type="checkbox" disabled /> <span style={{ opacity: 0.5 }}>同时删除关联的方案产物（暂未支持）</span>
              </label>
            </div>
            <div className="modal-foot">
              <button className="btn btn-ghost" onClick={() => setDeleteSession(null)} disabled={deletingSession}>取消</button>
              {/* commit 5h Phase 2: 改为归档 wired to POST /api/chat/sessions/:id/archive.
                  Soft-delete: row stays, is_archived=1; sidebar excludes archived
                  by default. If wrapper doesn't supply onArchiveSession (standalone
                  demo), the button stays disabled with a hint instead of pretending. */}
              <button
                className="btn btn-ghost"
                disabled={deletingSession || !onArchiveSession}
                title={onArchiveSession ? '把会话归档而不是永久删除 (可恢复)' : '归档功能需要 wrapper'}
                onClick={async () => {
                  if (!deleteSession || !onArchiveSession) return;
                  try {
                    await onArchiveSession(deleteSession.id);
                    setDeleteSession(null);
                  } catch {
                    /* keep modal open on error */
                  }
                }}
              >
                <Icon name="archive" size={13} /> 改为归档
              </button>
              <button className="btn btn-danger" onClick={commitDelete} disabled={deletingSession}>
                <Icon name="trash" size={13} /> {deletingSession ? '删除中…' : '永久删除'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Edit message modal */}
      {editingMessage && (
        <div className="modal-overlay" onClick={() => setEditingMessage(null)}>
          <div className="modal" onClick={e => e.stopPropagation()}>
            <div className="modal-head">
              <div className="modal-title"><Icon name="edit" size={14} /> 编辑消息后重发</div>
              <button className="btn-icon-ghost" onClick={() => setEditingMessage(null)} aria-label="关闭">
                <Icon name="x" size={14} />
              </button>
            </div>
            <div className="modal-body">
              <label className="modal-label">修改内容后将从此处 fork 对话</label>
              <textarea
                className="input"
                style={{ minHeight: 120, resize: 'vertical' }}
                value={editingText}
                onChange={(e) => setEditingText(e.target.value)}
                autoFocus
              />
            </div>
            <div className="modal-foot">
              <button className="btn btn-ghost" onClick={() => setEditingMessage(null)}>取消</button>
              <button
                className="btn btn-primary"
                disabled={!editingText.trim() || editingText.trim() === (editingMessage.text || editingMessage.content || '').trim()}
                onClick={() => {
                  onEditResend?.(editingMessage.id, editingText.trim());
                  setEditingMessage(null);
                }}
              >
                <Icon name="send" size={13} /> 重发
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

// =========================================================================
// Tool Timeline (shows all tool calls as a horizontal pipeline + expandable)
// =========================================================================
const ToolTimeline = ({ tools, openMap, setOpenMap }) => {
  // 默认折叠 — 与 backup Vue ChatView.vue 的 .activity-card 行为一致
  // (`expandedToolCalls` 起始 Set 为空, 即 isExpanded(`m${i}`) 为 false).
  // 14 个工具卡片堆在历史消息里很占视觉，默认收起更清爽；
  // 用户点头部展开后能看到全部 + 每个 tool-card 还能再点开看 results.
  const [railOpen, setRailOpen] = useState(false);

  const TOOL_ICONS = {
    web_search: 'globe',
    wechat_search: 'wechat',
    wechat_fetch: 'wechat',
    fetch_url: 'link',
    get_current_time: 'clock',
    calculate: 'calculator',
    list_skills: 'zap',
    generate_pptx: 'presentation',
    // Enterprise data tools
    company_search: 'briefcase',
    company_profile: 'briefcase',
    company_equity:  'users',
    company_risk:    'shield',
    industry_db:     'database',
    patent_search:   'pen',
    // Knowledge base
    kb_query:   'database',
    kb_search:  'database',
    // MCP servers
    mcp_filesystem: 'folder',
    mcp_github:     'git-branch',
    mcp_postgres:   'database',
    mcp_slack:      'message-square',
  };
  const allDone = tools.every(t => t.status === 'done');
  const anyRunning = tools.some(t => t.status === 'running');
  const totalDone = tools.reduce((acc, t) => acc + t.done, 0);
  const totalAll = tools.reduce((acc, t) => acc + t.total, 0);

  return (
    <div className={`tool-timeline ${railOpen ? 'expanded' : 'collapsed'}`}>
      <div
        className="tool-timeline-head"
        onClick={() => setRailOpen(o => !o)}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setRailOpen(o => !o); } }}
      >
        <div className="tool-timeline-summary">
          {/* 运行态指示器 — 靛紫胶囊 + 白色脉动点(indicatorBeat 动画);
              完成态 — 绿色 check-circle 在浅绿胶囊里。结构对齐备份 Vue 的
              .activity-indicator + .indicator-pulse, CSS 在 pages.css 的
              "Running-state animations restored" 段。 */}
          <span className={`tt-indicator ${anyRunning ? 'running' : 'done'}`}>
            {anyRunning ? (
              <span className="tt-indicator-pulse" />
            ) : (
              <Icon name="check-circle" size={13} />
            )}
          </span>
          <span className="tt-summary-label">工具调用</span>
          <span className="chip">{totalDone} / {totalAll}</span>
          {anyRunning && <span className="chip running"><span className="dot running" /> 进行中</span>}
        </div>
        <Icon name="chevron-down" size={12} className="tool-timeline-chev" />
      </div>
      {railOpen && (
        <div className="tool-timeline-rail">
          {tools.map((t, i) => (
            <React.Fragment key={t.id}>
              <ToolCard tool={t} icon={TOOL_ICONS[t.kind] || 'wrench'} open={openMap[t.id]}
                onToggle={() => setOpenMap(m => ({ ...m, [t.id]: !m[t.id] }))}
              />
              {i < tools.length - 1 && <div className="tool-timeline-link" />}
            </React.Fragment>
          ))}
        </div>
      )}
      {railOpen && tools.filter(t => openMap[t.id]).map(t => (
        <div key={t.id + '-detail'} className="tool-detail">
          <div className="tool-detail-head">
            <Icon name={TOOL_ICONS[t.kind] || 'wrench'} size={13} />
            <span className="tool-detail-name">{t.label}</span>
            <span className="mono muted">{t.detail}</span>
            <button className="btn-ghost-mini" onClick={() => setOpenMap(m => ({ ...m, [t.id]: false }))}>
              <Icon name="x" size={11} />
            </button>
          </div>
          {t.results && (
            <div className="tool-detail-results">
              {t.results.map((r, i) => (
                <a key={i} href={r.url || '#'} target="_blank" rel="noopener noreferrer" className="tool-result">
                  <div className="tool-result-title">{r.title}<Icon name="external" size={10} /></div>
                  <div className="tool-result-url mono">{r.url}</div>
                  <div className="tool-result-snippet">{r.snippet}</div>
                </a>
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  );
};

const ToolCard = ({ tool, icon, open, onToggle }) => {
  const isRunning = tool.status === 'running';
  const isNotice = tool.status === 'notice';
  const statusClass = isRunning ? 'running' : (isNotice ? 'notice' : 'done');
  return (
    <button className={`tool-card ${statusClass} ${open ? 'open' : ''}`} onClick={onToggle} aria-label={`${tool.label}工具详情`}>
      <div className="tool-card-icon">
        <Icon name={icon} size={13} />
      </div>
      <div className="tool-card-text">
        <div className="tool-card-label">{tool.label}</div>
        <div className="tool-card-detail mono">{tool.userMessage || tool.detail}</div>
        {tool.nextStep && <div className="tool-card-detail">{tool.nextStep}</div>}
      </div>
      <div className="tool-card-stat">
        {isRunning ? (
          <span className="dot running" />
        ) : isNotice ? (
          <span className="mono">提示</span>
        ) : (
          <span className="mono">{tool.done}/{tool.total}</span>
        )}
      </div>
    </button>
  );
};

// commit 5g: exported so HomePage (in app-core.jsx) can reuse this dropdown
// for its model switcher — same UX as chat composer's model menu.
export const ComposerMenu = ({ open, setOpen, trigger, items, onSelect, iconRender, showCheck = false, selectedId = null, hasSelection = false, emptyText = '暂无可选项', ariaLabel }) => {
  const showAccent = hasSelection || (showCheck && items.some(i => i.selected));
  return (
    <div style={{ position: 'relative' }}>
      <button className={`composer-tool ${showAccent ? 'has-selection' : ''}`} onClick={() => setOpen(o => !o)} aria-label={ariaLabel}>
        {trigger}
      </button>
      {open && (
        <>
          <div style={{ position: 'fixed', inset: 0, zIndex: 50 }} onClick={() => setOpen(false)} />
          <div className="composer-menu">
            {items.length === 0 ? (
              <div className="composer-menu-empty">{emptyText}</div>
            ) : items.map((it, index) => {
              const checked = (showCheck && it.selected) || selectedId === it.id;
              const showGroup = it.group && items[index - 1]?.group !== it.group;
              return (
                <React.Fragment key={it.id}>
                  {showGroup && <div className="composer-menu-group">{it.group}</div>}
                  <button
                    className={`composer-menu-item ${checked ? 'checked' : ''} ${showCheck ? 'multi' : 'single'}`}
                    onClick={() => onSelect(it)}
                  >
                    <div className="composer-menu-icon">{iconRender(it)}</div>
                    <div className="composer-menu-text">
                      <div className="composer-menu-name">{it.name}</div>
                      <div className="composer-menu-sub">{it.desc || it.sub || (it.docs ? `${it.docs} 文档` : '')}</div>
                    </div>
                    {checked && <Icon name="check" size={13} className="composer-menu-check" />}
                  </button>
                </React.Fragment>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
};

const ComposerResourceMenu = ({ open, setOpen, trigger, tooltip, items, onSelect, iconRender, showCheck = false, hasSelection = false, ariaLabel }) => {
  const [query, setQuery] = useState('');
  const [activeTab, setActiveTab] = useState('all');
  const q = query.trim().toLowerCase();
  const filteredItems = items.filter((it) => {
    const tabMatch = activeTab === 'all' || it.kind === activeTab || (activeTab === 'kb' && it.kind === 'kb-doc');
    const text = `${it.name || ''} ${it.desc || ''}`.toLowerCase();
    return tabMatch && (!q || text.includes(q));
  });
  const kbItems = filteredItems.filter((it) => it.kind === 'kb' || it.kind === 'kb-doc');
  const skillItems = filteredItems.filter((it) => it.kind === 'skill');
  const renderItem = (it) => (
    <button
      key={it.id}
      className={`resource-menu-item ${it.child ? 'child' : ''} ${it.selected ? 'checked' : ''}`}
      onClick={() => onSelect(it)}
    >
      <div className="resource-menu-icon">{iconRender(it)}</div>
      <div className="resource-menu-text">
        <div className="resource-menu-name">{it.name}</div>
        <div className="resource-menu-sub">{it.desc || it.sub || ''}</div>
      </div>
      {showCheck && it.selected && <Icon name="check" size={13} className="composer-menu-check" />}
    </button>
  );

  return (
    <div className="composer-tool-wrap">
      <button className={`composer-tool ${hasSelection ? 'has-selection' : ''}`} onClick={() => setOpen(o => !o)} aria-label={ariaLabel}>
        {trigger}
      </button>
      {tooltip && !open && <div className="composer-tool-tip" role="tooltip">{tooltip}</div>}
      {open && (
        <>
          <div style={{ position: 'fixed', inset: 0, zIndex: 50 }} onClick={() => setOpen(false)} />
          <div className="composer-resource-menu">
            <div className="resource-menu-search">
              <Icon name="search" size={18} />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜索技能/知识库"
                autoFocus
              />
            </div>
            <div className="resource-menu-tabs">
              {RESOURCE_TABS.map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  className={activeTab === tab.id ? 'active' : ''}
                  onClick={() => setActiveTab(tab.id)}
                >
                  {tab.label}
                </button>
              ))}
            </div>
            <div className="resource-menu-scroll">
              {(activeTab === 'all' || activeTab === 'kb') && (
                <div className="resource-menu-section">
                  <div className="resource-menu-section-title">知识库</div>
                  {kbItems.length ? kbItems.map(renderItem) : activeTab === 'kb' && <div className="resource-menu-empty">暂无匹配资源</div>}
                </div>
              )}
              {(activeTab === 'all' || activeTab === 'skill') && (
                <div className="resource-menu-section">
                  <div className="resource-menu-section-title">技能</div>
                  {skillItems.length ? skillItems.map(renderItem) : activeTab === 'skill' && <div className="resource-menu-empty">暂无匹配资源</div>}
                </div>
              )}
              {!filteredItems.length && activeTab === 'all' && <div className="resource-menu-empty">暂无匹配资源</div>}
            </div>
            <button type="button" className="resource-menu-manage" onClick={() => setOpen(false)}>管理工具</button>
          </div>
        </>
      )}
    </div>
  );
};

