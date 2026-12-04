import { shouldEnableToolsForTemplate } from '../services/generationPolicy.js';

const TEXT_TYPES = new Set([
  'application/json',
  'application/xml',
  'application/yaml',
  'application/x-yaml',
  'text/markdown',
  'text/csv',
]);

const TPL_MAP = {
  map: 'panorama',
  concept: 'report',
  impl: 'apidoc',
  enterprise: 'enterprise',
  disclosure: 'disclosure',
  contract: 'contract',
};

const CONTRACT_REVIEW_INPUT_MAX = 48_000;

export function flattenSourceModels(sourcesData) {
  if (!Array.isArray(sourcesData?.sources)) return [];
  const out = [];
  // R5 (2026-05-07): 多 key 池去重 — 同 source name + 同 modelId 折叠成一条.
  // 真实场景: 4 把 SiliconFlow key 配成 4 个 source, name/url/models 完全相同,
  // 仅 idx 0/1/2/3 + key 不同. 不去重菜单会把每个 model 显示 4 次.
  // 折叠后保留第一个 sourceIdx; backend ai_proxy._candidate_source_indices 会
  // 自动 fanout 到所有同 model 的 source 做 failover, 用户 0 感知.
  const seen = new Set();
  sourcesData.sources.forEach((src, sourceIdx) => {
    const sourceName = src?.name || `Source ${sourceIdx}`;
    for (const model of (Array.isArray(src?.models) ? src.models : [])) {
      const dedupKey = `${sourceName}\u0001${model}`;
      if (seen.has(dedupKey)) continue;
      seen.add(dedupKey);
      out.push({
        id: `src${sourceIdx}:${model}`,
        modelId: model,
        name: model,
        sub: sourceName,
        group: sourceName,
        sourceIdx,
      });
    }
  });
  return out;
}

export async function buildJobInputWithFiles(input, files) {
  const base = String(input || '').trim();
  const textParts = [];
  const skipped = [];
  for (const file of Array.from(files || [])) {
    const name = String(file?.name || 'attachment');
    if (isTextFile(file)) {
      const text = await file.text();
      textParts.push(`附件：${name}\n${String(text || '').slice(0, 20000)}`);
    } else {
      skipped.push(`${name}（首页生成任务仅支持文本附件）`);
    }
  }
  const chunks = [base, ...textParts].filter(Boolean);
  if (skipped.length) chunks.push(`未纳入生成的附件：${skipped.join('、')}`);
  return chunks.join('\n\n---\n');
}

export async function buildJobPayload(form = {}) {
  const hasFiles = Array.from(form.files || []).length > 0;
  const tplType = form.template === 'concept' && hasFiles
    ? 'panorama'
    : TPL_MAP[form.template] || form.template || 'report';
  const isEnterprise = tplType === 'enterprise';
  return {
    input: tplType === 'contract'
      ? buildContractReviewInput(form)
      : await buildJobInputWithFiles(form.input, form.files),
    tplType,
    model: form.modelId || form.model,
    sourceIdx: Number.isFinite(Number(form.sourceIdx)) ? Number(form.sourceIdx) : 0,
    thinkOn: form.thinkOn !== false,
    enableTools: shouldEnableToolsForTemplate(tplType, form.enableTools),
    orchestrator: isEnterprise && form.orchestrator !== false,
  };
}

export function buildContractReviewInput(form = {}) {
  const parsedFiles = Array.from(form.parsedFiles || []).filter(item => String(item?.text || '').trim());
  if (!parsedFiles.length) throw new Error('请先上传合同文件');
  const meta = form.contractMeta || {};
  const header = [
    `我方身份=【${String(meta.partyRole || '甲方').trim() || '甲方'}】`,
    `合同类型=【${String(meta.contractType || '').trim()}】`,
    `合同标的物=【${String(meta.subjectMatter || '').trim()}】`,
    `我方核心诉求=【${String(meta.coreDemand || '').trim()}】`,
  ];
  const extra = String(form.input || '').trim();
  if (extra) header.push(`补充说明=【${extra}】`);
  const docs = parsedFiles.map((file) => {
    const name = String(file?.name || file?.filename || '合同文件');
    return `附件：${name}\n${String(file?.text || '').trim()}`;
  }).join('\n\n---\n');
  return `${header.join('\n')}\n\n---\n合同正文：\n${docs}`.slice(0, CONTRACT_REVIEW_INPUT_MAX);
}

function stringifyApiDetail(detail) {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => stringifyApiDetail(item)).filter(Boolean).join('；');
  }
  if (detail && typeof detail === 'object') {
    const loc = Array.isArray(detail.loc) ? detail.loc.join('.') : '';
    const msg = typeof detail.msg === 'string' ? detail.msg : '';
    if (loc && msg) return `${loc}: ${msg}`;
    if (typeof detail.message === 'string') return detail.message;
    if (detail.error) return stringifyApiDetail(detail.error);
    try { return JSON.stringify(detail); } catch { return String(detail); }
  }
  return detail == null ? '' : String(detail);
}

export function formatApiErrorMessage(err, fallback = '提交失败,请重试') {
  const data = err?.response?.data;
  const msg =
    stringifyApiDetail(data?.detail) ||
    stringifyApiDetail(data?.error) ||
    stringifyApiDetail(err?.message);
  return msg || fallback;
}

export function isTextFile(file) {
  const type = String(file?.type || '').toLowerCase();
  const name = String(file?.name || '');
  return type.startsWith('text/') || TEXT_TYPES.has(type) || /\.(txt|md|csv|json|xml|yaml|yml|log)$/i.test(name);
}
