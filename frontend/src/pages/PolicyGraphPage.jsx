import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import DOMPurify from 'dompurify';
import Graph from 'graphology';
import forceAtlas2 from 'graphology-layout-forceatlas2';
import noverlap from 'graphology-layout-noverlap';
import louvain from 'graphology-communities-louvain';
import EdgeCurveProgram from '@sigma/edge-curve';
import { marked } from 'marked';
import Sigma from 'sigma';

import Icon from '../components/Icon.jsx';
import api from '../api/client.js';

const NODE_COLORS = {
  PolicyDocument: '#2563eb',
  PolicyClause: '#7c3aed',
  Department: '#0f766e',
  Region: '#0891b2',
  Topic: '#ea580c',
  Benefit: '#16a34a',
  Requirement: '#dc2626',
  Deadline: '#9333ea',
  EnterpriseType: '#64748b',
  EvidenceSource: '#f59e0b',
  IssuerHub: '#db2777',
};

const NODE_LABELS = {
  PolicyDocument: '政策文件',
  PolicyClause: '条款',
  Department: '部门',
  Region: '地区',
  Topic: '主题',
  Benefit: '补贴奖励',
  Requirement: '申报条件',
  Deadline: '截止时间',
  EnterpriseType: '适用企业',
  EvidenceSource: '证据源',
  IssuerHub: '发布机构',
};

const RELATION_EDGE_STYLES = {
  region_hierarchy: { label: '地区层级', color: '#2563eb', size: 2.2 },
  policy_lifecycle: { label: '政策承接', color: '#7c3aed', size: 2.6 },
  time_sequence: { label: '时间延续', color: '#16a34a', size: 1.8 },
  issuer_group: { label: '发布机构', color: '#db2777', size: 2.4 },
};

const DEFAULT_RELATION_FILTERS = {
  types: {
    region_hierarchy: true,
    policy_lifecycle: true,
    time_sequence: true,
    issuer_group: true,
  },
  minConfidence: 0.55,
};

const GRAPH_LABEL_MAX_CHARS = 22;

// Sigma 固定 settings 上提到模块顶层（P3-3 audit）：避免每次 useEffect 重建对象。
// nodeReducer/edgeReducer 因 capture useEffect 内闭包（sigmaGraph + selectedNodeRef + hoveredNodeRef）仍留在原处内联。
const SIGMA_BASE_SETTINGS = {
  renderEdgeLabels: false,
  minCameraRatio: 0.2,
  maxCameraRatio: 2.8,
  defaultEdgeType: 'curve',
  edgeProgramClasses: {
    curve: EdgeCurveProgram,
  },
  labelDensity: 0.08,
  labelRenderedSizeThreshold: 14,
};

function nodeColor(type) {
  return NODE_COLORS[type] || '#94a3b8';
}

function hexToRgba(hex, alpha = 1) {
  const m = /^#([0-9a-f]{6})$/i.exec(hex);
  if (!m) return hex;
  const r = parseInt(m[1].substring(0, 2), 16);
  const g = parseInt(m[1].substring(2, 4), 16);
  const b = parseInt(m[1].substring(4, 6), 16);
  return `rgba(${r},${g},${b},${alpha})`;
}

function nodeSize(type, degree = 1, node = {}) {
  if (type === 'IssuerHub') {
    const count = Number(node.document_count || degree || 1);
    return Math.min(50, 18 + Math.sqrt(Math.max(1, count)) * 6);
  }
  // 拉开 hub vs 叶子节点尺寸差距 (~3x), 恢复视觉层级感
  // degree=1 → ~12, degree=4 → ~17, degree=9 → ~22, degree=16 → ~26, degree=36+ → capped 36
  const base = type === 'PolicyDocument' ? 8 : type === 'EvidenceSource' ? 5 : 6;
  return Math.min(36, base + Math.sqrt(Math.max(0, degree)) * 4.2);
}

function stableHash(value) {
  let hash = 0;
  const text = String(value || '');
  for (let i = 0; i < text.length; i += 1) {
    hash = ((hash << 5) - hash + text.charCodeAt(i)) | 0;
  }
  return Math.abs(hash);
}

function edgeSpringLength(type) {
  if (type === 'policy_lifecycle') return 1.15;
  if (type === 'issuer_group') return 1.05;
  if (type === 'region_hierarchy') return 1.3;
  if (type === 'time_sequence') return 1.45;
  if (type === 'ISSUED_BY') return 1.45;
  if (type === 'HAS_TOPIC') return 1.75;
  if (type === 'HAS_REQUIREMENT' || type === 'HAS_BENEFIT') return 2.05;
  if (type === 'EVIDENCED_BY') return 2.35;
  return 2;
}

function isRelationEdge(edge) {
  return Boolean(edge?.attrs?.relation_engine || RELATION_EDGE_STYLES[edge?.type]);
}

function relationLabel(type, registry = {}) {
  return registry?.[type]?.label || RELATION_EDGE_STYLES[type]?.label || sourceTypeLabel(type);
}

function relationEdgeStyle(edge) {
  const confidence = typeof edge.confidence === 'number' ? edge.confidence : Number(edge.weight || 0.7);
  // alpha 随 confidence 提升：conf=0.55 → 0.25, conf=1.0 → 0.85。让弱推断边冷下去、强证据边醒目
  const alpha = 0.25 + Math.max(0, Math.min(1, (confidence - 0.55) / 0.45)) * 0.6;
  const style = RELATION_EDGE_STYLES[edge.type];
  if (!style) {
    const isEvidence = edge.type === 'EVIDENCED_BY';
    return {
      color: hexToRgba(isEvidence ? '#f59e0b' : '#cbd5e1', alpha),
      size: isEvidence ? 1.4 : 1,
    };
  }
  return {
    color: hexToRgba(style.color, alpha),
    size: style.size + Math.max(0, confidence - 0.55) * 1.8,
  };
}

function relationReasons(edge) {
  const reasons = edge?.reasons || edge?.attrs?.reasons || [];
  return Array.isArray(reasons) ? reasons.filter(Boolean) : [];
}

function graphNodeLabel(node) {
  const label = String(node?.label || node?.title || node?.document_id || node?.id || '')
    .replace(/[《》]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  const max = node?.type === 'IssuerHub' ? 18 : GRAPH_LABEL_MAX_CHARS;
  return shortText(label, max);
}

function drawRoundRect(context, x, y, width, height, radius) {
  const r = Math.min(radius, width / 2, height / 2);
  context.beginPath();
  context.moveTo(x + r, y);
  context.lineTo(x + width - r, y);
  context.quadraticCurveTo(x + width, y, x + width, y + r);
  context.lineTo(x + width, y + height - r);
  context.quadraticCurveTo(x + width, y + height, x + width - r, y + height);
  context.lineTo(x + r, y + height);
  context.quadraticCurveTo(x, y + height, x, y + height - r);
  context.lineTo(x, y + r);
  context.quadraticCurveTo(x, y, x + r, y);
  context.closePath();
}

function renderGraphLabel(context, data, settings) {
  const label = String(data.label || '').trim();
  if (!label) return;

  const nodeSizeValue = Number(data.size || settings.defaultNodeSize || 10);
  const fontSize = Math.max(11, Math.min(13, Number(settings.labelSize || 12) + (nodeSizeValue > 20 ? 1 : 0)));
  const fontFamily = settings.labelFont || 'Inter, "Microsoft YaHei", Arial, sans-serif';
  const fontWeight = settings.labelWeight || '700';
  const offsetX = nodeSizeValue + Math.max(7, nodeSizeValue * 0.26);
  const x = data.x + offsetX;
  const y = data.y + Math.min(4, nodeSizeValue * 0.15);
  const paddingX = 7;
  const paddingY = 4;

  context.save();
  context.font = `${fontWeight} ${fontSize}px ${fontFamily}`;
  context.textBaseline = 'middle';
  context.textAlign = 'left';

  const textWidth = Math.ceil(context.measureText(label).width);
  const boxWidth = textWidth + paddingX * 2 + 8;
  const boxHeight = fontSize + paddingY * 2;
  const boxX = x - paddingX;
  const boxY = y - boxHeight / 2;

  drawRoundRect(context, boxX, boxY, boxWidth, boxHeight, 8);
  context.fillStyle = 'rgba(255, 255, 255, .88)';
  context.fill();
  context.strokeStyle = 'rgba(148, 163, 184, .18)';
  context.lineWidth = 1;
  context.stroke();

  context.beginPath();
  context.arc(x - 1, y, 2.2, 0, Math.PI * 2);
  context.fillStyle = data.color || '#2563eb';
  context.fill();

  context.fillStyle = '#334155';
  context.fillText(label, x + 6, y);
  context.restore();
}

function initialRadius(type, degree) {
  if (type === 'IssuerHub') return 0.9 + Math.min(1.2, degree * 0.05);
  if (type === 'PolicyDocument') return 1.2 + Math.min(1.4, degree * 0.08);
  if (type === 'PolicyClause') return 2.2;
  if (type === 'EvidenceSource') return 3.25;
  return 2.7;
}

function shortText(value, max = 80) {
  const text = String(value || '').trim();
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

function domainOf(url) {
  try {
    return new URL(url).hostname;
  } catch {
    return '';
  }
}

function yearOf(value) {
  const text = String(value || '');
  const match = text.match(/(?:19|20)\d{2}/);
  return match ? match[0] : '';
}

function dateOf(value) {
  const text = String(value || '');
  // ISO 格式 YYYY-MM-DD（最常见，比如 2026-05-19T20:06:04）
  const isoMatch = text.match(/(?:19|20)\d{2}-\d{2}-\d{2}/);
  if (isoMatch) return isoMatch[0];
  // 中文日期 YYYY年M月D日（很多政策正文/截止时间这样写）
  const cnMatch = text.match(/((?:19|20)\d{2})年(\d{1,2})月(\d{1,2})日/);
  if (cnMatch) {
    const [, y, m, d] = cnMatch;
    return `${y}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
  }
  return yearOf(text) || '未知时间';
}

function firstValue(values, fallback = '未分类') {
  return Array.isArray(values) && values.length ? values[0] : fallback;
}

function sourceTypeLabel(value) {
  const labels = {
    web: '网页',
    wechat: '公众号',
    file: '文件',
    manual: '文本来源',
    source: '来源',
    relation: '关系证据',
  };
  return labels[value] || value || '未知类型';
}

function groupEvidenceBySource(evidence) {
  const groups = [];
  const byKey = new Map();
  for (const item of evidence || []) {
    const sourceKey = String(item.url || item.title || item.id || '').trim() || `source:${groups.length}`;
    if (!byKey.has(sourceKey)) {
      const group = {
        key: sourceKey,
        primary: item,
        items: [],
      };
      byKey.set(sourceKey, group);
      groups.push(group);
    }
    byKey.get(sourceKey).items.push(item);
  }
  return groups;
}

function buildNodeDocumentLookup(graphData) {
  const nodes = Array.isArray(graphData?.nodes) ? graphData.nodes : [];
  const edges = Array.isArray(graphData?.edges) ? graphData.edges : [];
  const evidence = Array.isArray(graphData?.evidence) ? graphData.evidence : [];
  const lookup = new Map();
  const nodeById = new Map(nodes.map((node) => [node.id, node]));
  const evidenceDocumentById = new Map(
    evidence
      .filter((item) => item.id && item.document_id)
      .map((item) => [item.id, item.document_id])
  );

  const documentIdForNode = (node) => {
    if (!node) return '';
    if (node.document_id) return node.document_id;
    if (node.evidence_id && evidenceDocumentById.has(node.evidence_id)) {
      return evidenceDocumentById.get(node.evidence_id);
    }
    return '';
  };

  for (const node of nodes) {
    const documentId = documentIdForNode(node);
    if (documentId) lookup.set(node.id, documentId);
  }

  for (const edge of edges) {
    const sourceDoc = lookup.get(edge.source) || documentIdForNode(nodeById.get(edge.source));
    const targetDoc = lookup.get(edge.target) || documentIdForNode(nodeById.get(edge.target));
    const evidenceDoc = (edge.evidence_ids || [])
      .map((id) => evidenceDocumentById.get(id))
      .find(Boolean);
    const documentId = sourceDoc || targetDoc || evidenceDoc || '';
    if (!documentId) continue;
    if (!lookup.has(edge.source)) lookup.set(edge.source, documentId);
    if (!lookup.has(edge.target)) lookup.set(edge.target, documentId);
  }

  return lookup;
}

function stripFrontmatter(markdown) {
  return String(markdown || '').replace(/^---[\s\S]*?---\s*/, '').trim();
}

function stripLegacyCollectorSections(markdown) {
  const text = stripFrontmatter(markdown);
  const contentMarker = '\n## Content\n';
  if (text.includes('## Collection Metadata') && text.includes(contentMarker)) {
    return text.slice(text.indexOf(contentMarker) + contentMarker.length).trim();
  }
  return text;
}

function stripDuplicateReaderTitle(markdown) {
  return stripLegacyCollectorSections(markdown).replace(/^#\s+[^\n]+\n+/, '').trim();
}

// 显式 DOMPurify 白名单 (P3-2 audit)：默认配置已禁多数危险标签，
// 这里再加显式 FORBID 列表作为防御深度，避免后续 marked 版本回归或配置漂移引入 XSS。
const DOMPURIFY_POLICY = {
  FORBID_TAGS: ['style', 'iframe', 'script', 'object', 'embed', 'form'],
  FORBID_ATTR: ['onerror', 'onload', 'onclick', 'onmouseover', 'onfocus', 'onblur', 'formaction'],
};

function renderMarkdown(markdown) {
  try {
    return DOMPurify.sanitize(marked.parse(stripDuplicateReaderTitle(markdown), { breaks: false }), DOMPURIFY_POLICY);
  } catch {
    return DOMPurify.sanitize(`<pre>${String(markdown || '')}</pre>`, DOMPURIFY_POLICY);
  }
}

function buildVisibleGraph(graphData, filters) {
  const sourceNodes = Array.isArray(graphData?.nodes) ? graphData.nodes : [];
  const sourceEdges = Array.isArray(graphData?.edges) ? graphData.edges : [];
  const search = filters.search.trim().toLowerCase();
  const relationFilters = filters.relationFilters || DEFAULT_RELATION_FILTERS;
  const minConfidence = Number(relationFilters.minConfidence || 0);
  const graphNodes = sourceNodes.filter((node) => node.type === 'PolicyDocument' || node.type === 'IssuerHub');
  const nodeById = new Map(graphNodes.map((node) => [node.id, node]));
  const labelMatches = (node) => {
    const label = String(node.label || '').toLowerCase();
    return !search || label.includes(search);
  };
  const policyIds = new Set(
    graphNodes
      .filter((node) => node.type === 'PolicyDocument' && labelMatches(node))
      .map((node) => node.id)
  );
  const hubIds = new Set(
    graphNodes
      .filter((node) => node.type === 'IssuerHub' && labelMatches(node))
      .map((node) => node.id)
  );

  const candidateEdges = sourceEdges.filter((edge) => {
    if (!nodeById.has(edge.source) || !nodeById.has(edge.target)) return false;
    if (!isRelationEdge(edge)) return true;
    if (relationFilters.types?.[edge.type] === false) return false;
    const confidence = typeof edge.confidence === 'number' ? edge.confidence : Number(edge.weight || 0);
    return confidence >= minConfidence;
  });

  if (search) {
    candidateEdges.forEach((edge) => {
      if (edge.type !== 'issuer_group') return;
      const source = nodeById.get(edge.source);
      const target = nodeById.get(edge.target);
      const hub = source?.type === 'IssuerHub' ? source : target?.type === 'IssuerHub' ? target : null;
      const policy = source?.type === 'PolicyDocument' ? source : target?.type === 'PolicyDocument' ? target : null;
      if (!hub || !policy) return;
      if (policyIds.has(policy.id)) hubIds.add(hub.id);
      if (hubIds.has(hub.id)) policyIds.add(policy.id);
    });
  }

  const nodeIds = new Set([...policyIds, ...hubIds]);
  const nodes = graphNodes.filter((node) => nodeIds.has(node.id));
  const edges = candidateEdges.filter((edge) => nodeIds.has(edge.source) && nodeIds.has(edge.target));

  // 隐藏孤立节点 (degree=0): 后端采集了但未建立任何关系的“废节点”，是视觉噪声源
  const degree = new Map();
  edges.forEach((edge) => {
    degree.set(edge.source, (degree.get(edge.source) || 0) + 1);
    degree.set(edge.target, (degree.get(edge.target) || 0) + 1);
  });
  const connectedNodes = nodes.filter((node) => (degree.get(node.id) || 0) > 0);
  const connectedIds = new Set(connectedNodes.map((n) => n.id));
  const connectedEdges = edges.filter((e) => connectedIds.has(e.source) && connectedIds.has(e.target));

  return { nodes: connectedNodes, edges: connectedEdges };
}

function buildSigmaGraph(nodes, edges) {
  const graph = new Graph({ multi: false, allowSelfLoops: false });
  const degree = new Map();
  for (const edge of edges) {
    degree.set(edge.source, (degree.get(edge.source) || 0) + 1);
    degree.set(edge.target, (degree.get(edge.target) || 0) + 1);
  }

  // 1. 加节点 + circular 初始位置（ForceAtlas2 不能从 x=y=0 起步）
  nodes.forEach((node, idx) => {
    const type = node.type || 'Other';
    const hash = stableHash(node.id);
    const angle = ((idx / Math.max(1, nodes.length)) * Math.PI * 2) + ((hash % 41) / 41) * 0.8;
    const radius = initialRadius(type, degree.get(node.id) || 1) + ((hash % 17) - 8) * 0.05;
    graph.addNode(node.id, {
      ...node,
      domainType: type,
      type: 'circle',
      x: Math.cos(angle) * radius,
      y: Math.sin(angle) * radius,
      label: node.label,
      color: nodeColor(type),
      size: nodeSize(type, degree.get(node.id) || 1, node),
    });
  });

  // 2. 加边 (去重同一对节点间的多重边)
  const visibleEdgePairs = new Set();
  edges.forEach((edge) => {
    if (!graph.hasNode(edge.source) || !graph.hasNode(edge.target)) return;
    const pairKey = [edge.source, edge.target].sort().join('::');
    if (visibleEdgePairs.has(pairKey)) return;
    visibleEdgePairs.add(pairKey);
    const edgeId = edge.id || `${edge.source}->${edge.target}:${edge.type}`;
    if (graph.hasEdge(edge.source, edge.target) || graph.hasEdge(edge.target, edge.source)) return;
    const style = relationEdgeStyle(edge);
    graph.addEdgeWithKey(edgeId, edge.source, edge.target, {
      ...edge,
      relationType: edge.type,
      type: 'curve',
      label: edge.attrs?.label || relationLabel(edge.type),
      color: style.color,
      size: style.size,
    });
  });

  // 3. ForceAtlas2 主布局（Gephi 核心算法）：
  //   - inferSettings 提供 N 自适应基线
  //   - linLogMode 让密集集群分散（被挤一坨的主因）
  //   - outboundAttractionDistribution 避免 hub 节点拉住边缘项
  //   - adjustSizes 参考节点实际大小避免互盖
  //   - scalingRatio/gravity 在基线上加压，对带长标签的中文政策图谱更舒展
  // 任何运行时错误（空图、孤立子图、NaN）都不应拖垮 React 渲染，所以兜底降级。
  try {
    if (graph.order > 1 && graph.size > 0) {
      const fa2Settings = forceAtlas2.inferSettings(graph);
      forceAtlas2.assign(graph, {
        iterations: 500,
        settings: {
          ...fa2Settings,
          linLogMode: true,
          outboundAttractionDistribution: true,
          adjustSizes: true,
          scalingRatio: 30,
          strongGravityMode: false,
          gravity: 0.5,
        },
      });

      // 4. Noverlap 抗重叠后处理 (Gephi 标准 pipeline)：FA2 决定聘集/形状，
      //    Noverlap 抠掉物理重叠，强制节点之间留 margin。
      //    专门解决“挤一塨”问题 —— 这是 FA2 单独不能解决的。
      noverlap.assign(graph, {
        maxIterations: 100,
        settings: {
          margin: 20,
          ratio: 1.0,
          expansion: 1.15,
          speed: 3,
        },
      });
    }
  } catch (err) {
    // 降级：保留 circular 初始位置 (或 FA2 部分结果)，不阻塞渲染
    // eslint-disable-next-line no-console
    console.warn('[buildSigmaGraph] FA2 或 Noverlap 失败，降级上一阶段布局:', err);
  }

  // 5. Louvain 社区检测 + 颜色着色 (Sigma.js 官方 demo 标准做法)
  //    按图结构连通性自动分群，每群一种颜色。比按 type 着色更能反映“政策圈子”
  //    IssuerHub (发文机构) 保留原色作为语义错讯
  try {
    if (graph.order > 1 && graph.size > 0) {
      louvain.assign(graph, { nodeCommunityAttribute: 'community' });
      const palette = [
        '#3b82f6', '#8b5cf6', '#10b981', '#f59e0b',
        '#ef4444', '#06b6d4', '#ec4899', '#84cc16',
      ];
      graph.forEachNode((nodeKey, attrs) => {
        if (attrs.domainType === 'IssuerHub') return;
        const comm = attrs.community ?? 0;
        graph.setNodeAttribute(nodeKey, 'color', palette[comm % palette.length]);
      });
    }
  } catch (err) {
    console.warn('[buildSigmaGraph] Louvain 社区检测失败, 保留按类型着色:', err);
  }

  return graph;
}

function StatCard({ label, value }) {
  return (
    <div className="policy-stat-card">
      <div className="policy-stat-value">{value}</div>
      <div className="policy-stat-label">{label}</div>
    </div>
  );
}

function DocumentSourceStack({ evidence, documentId, expanded, onToggleExpand, onOpenReader }) {
  const groupedEvidence = useMemo(() => groupEvidenceBySource(evidence), [evidence]);
  const visibleEvidence = expanded ? groupedEvidence : groupedEvidence.slice(0, 4);
  return (
    <div className="policy-doc-source-stack" aria-label="来源链">
      <div className="policy-doc-source-rail">
        <span>来源链</span>
      </div>
      <div className="policy-doc-source-items">
        <div className="policy-doc-source-summary">
          <strong>{groupedEvidence.length}</strong>
          <span>个来源</span>
          {evidence.length > groupedEvidence.length ? (
            <span className="policy-doc-source-summary-extra">{evidence.length} 条片段</span>
          ) : null}
          {groupedEvidence.length > 4 ? (
            <button type="button" onClick={onToggleExpand}>
              {expanded ? '收起' : `查看全部 ${groupedEvidence.length} 个来源`}
            </button>
          ) : null}
          <button type="button" onClick={(event) => onOpenReader(documentId, event)}>
            查看本地整理稿
          </button>
        </div>
        {visibleEvidence.length ? visibleEvidence.map((group, index) => {
          const item = group.primary || {};
          return (
            <div
              className="policy-doc-source-item"
              key={group.key}
              style={{ '--stack-index': index }}
              role="button"
              tabIndex={0}
              onClick={(event) => onOpenReader(documentId, event)}
              onKeyDown={(event) => {
                if (event.key !== 'Enter' && event.key !== ' ') return;
                onOpenReader(documentId, event);
              }}
            >
              <span className="policy-doc-source-dot" />
              <div className="policy-doc-source-content">
                <div className="policy-doc-source-top">
                  <strong>{shortText(item.title || item.url || '证据源', 34)}</strong>
                  <em>{sourceTypeLabel(item.source_type || item.kind || 'source')}</em>
                </div>
                <p>{shortText(item.snippet || item.url || '暂无原文片段', 54)}</p>
                <div className="policy-doc-source-meta">
                  <span>本地整理稿</span>
                  {group.items.length > 1 ? <span>同源 {group.items.length} 条片段</span> : null}
                  {typeof item.confidence === 'number' ? <span>置信度 {item.confidence.toFixed(2)}</span> : null}
                  {item.url ? <span>原文已留痕</span> : null}
                  <button type="button" onClick={(event) => onOpenReader(documentId, event)}>
                    查看自动整理稿 <Icon name="book" size={10} />
                  </button>
                </div>
              </div>
            </div>
          );
        }) : (
          <div className="policy-doc-source-empty">暂无来源证据，等待人工校验。</div>
        )}
        {groupedEvidence.length > visibleEvidence.length ? (
          <button className="policy-doc-source-more" type="button" onClick={onToggleExpand}>
            展开剩余 {groupedEvidence.length - visibleEvidence.length} 个来源
          </button>
        ) : groupedEvidence.length > 4 && expanded ? (
          <button className="policy-doc-source-more" type="button" onClick={onToggleExpand}>
            收起来源链
          </button>
        ) : null}
      </div>
    </div>
  );
}

function PolicyReaderOverlay({ record, loading, error, onClose }) {
  const policyDocument = record?.document || {};
  const rawSummary = record?.summary || {};
  // 兜底标准化：历史/异常数据里这些字段可能是 null / 字符串，统一兜回数组，
  // 避免下方 .map / .find / .join 在非数组上崩溃（点击图谱球后白屏的根因）。
  const asArray = (value) => (Array.isArray(value) ? value : []);
  const summary = {
    department: rawSummary.department || '',
    regions: asArray(rawSummary.regions),
    topics: asArray(rawSummary.topics),
    deadlines: asArray(rawSummary.deadlines),
    benefits: asArray(rawSummary.benefits),
    requirements: asArray(rawSummary.requirements),
    enterprise_types: asArray(rawSummary.enterprise_types),
    clauses: asArray(rawSummary.clauses),
  };
  const isFallbackOnly = record?.auto_extraction?.mode === 'search_fallback_only';
  const sourceUrl = policyDocument.source_url || record?.evidence?.find((item) => item.url)?.url || '';
  const html = useMemo(() => renderMarkdown(record?.reader_markdown || record?.markdown || ''), [record?.reader_markdown, record?.markdown]);

  const [activeTab, setActiveTab] = useState('briefing'); // 'briefing' | 'document'

  useEffect(() => {
    const handleKeyDown = (event) => {
      if (event.key === 'Escape') onClose();
    };
    window.document.addEventListener('keydown', handleKeyDown);
    return () => window.document.removeEventListener('keydown', handleKeyDown);
  }, [onClose]);

  // 1) 智能计算申报窗口倒计时/截止状态
  const deadlineStatus = useMemo(() => {
    const deadlines = summary.deadlines || [];
    if (!deadlines.length) {
      return { text: '常年受理 / 无明确申报截止', type: 'open', daysLeft: null };
    }
    // 提取第一个看似日期的字符串 (e.g., "2026-06-30")
    const datePattern = /(\d{4}-\d{2}-\d{2})/;
    const foundDate = deadlines.find(d => datePattern.test(d));
    if (!foundDate) {
      return { text: deadlines.join('、'), type: 'info', daysLeft: null };
    }

    try {
      const targetDate = new Date(foundDate);
      const today = new Date();
      // 清空时分秒，只比日期
      targetDate.setHours(0,0,0,0);
      today.setHours(0,0,0,0);

      const diffTime = targetDate.getTime() - today.getTime();
      const diffDays = Math.ceil(diffTime / (1000 * 60 * 60 * 24));

      if (diffDays > 0) {
        return {
          text: `🔥 申报进行中 · 距离截止仅剩 ${diffDays} 天 (${foundDate})`,
          type: 'active',
          daysLeft: diffDays
        };
      } else if (diffDays === 0) {
        return {
          text: `⚠️ 今天是最后一天申报！请抓取窗口 (${foundDate})`,
          type: 'warning',
          daysLeft: 0
        };
      } else {
        return {
          text: `⏹️ 申报已截止 (截止于 ${foundDate})`,
          type: 'closed',
          daysLeft: diffDays
        };
      }
    } catch {
      return { text: deadlines.join('、'), type: 'info', daysLeft: null };
    }
  }, [summary.deadlines]);

  return createPortal(
    <div className="policy-reader-shell" role="dialog" aria-modal="true" aria-label="政策自动整理稿阅读器">
      <div className="policy-reader-backdrop" onClick={onClose} />
      <article className="policy-reader-panel">
        <button className="policy-reader-close" type="button" onClick={onClose} aria-label="关闭自动整理稿">
          <Icon name="x" size={16} />
        </button>
        <div className="policy-reader-body">
          {loading ? (
            <div className="policy-reader-state">正在读取政策收集器自动整理稿…</div>
          ) : error ? (
            <div className="policy-reader-state is-error">{error}</div>
          ) : (
            <section className="policy-reader-article">
              <div className="policy-reader-kicker">{isFallbackOnly ? '原文提取待重试' : '政策收集器自动整理稿'}</div>
              <h2>{policyDocument.title || '政策自动整理稿'}</h2>

              {/* 原文链接及信息卡 */}
              <section className="policy-reader-source-card">
                <div>
                  <strong>{isFallbackOnly ? '原文未完成提取' : '本地整理稿'}</strong>
                  <span>
                    {isFallbackOnly
                      ? `${domainOf(sourceUrl) || '来源'} 仅保留为待重试线索`
                      : (sourceUrl ? `${domainOf(sourceUrl)} 原文已留痕` : '本地上传或平台采集')}
                  </span>
                </div>
                {sourceUrl ? (
                  <a href={sourceUrl} target="_blank" rel="noreferrer">
                    查看原文链接 <Icon name="external" size={13} />
                  </a>
                ) : null}
              </section>

              {/* 极其高端的双 Tab 选项卡（对标极简文件心智） */}
              <div className="policy-reader-tabs">
                <button
                  type="button"
                  className={`policy-reader-tab-btn ${activeTab === 'briefing' ? 'is-active' : ''}`}
                  onClick={() => setActiveTab('briefing')}
                >
                  <Icon name="book" size={14} />
                  <span>💡 智能核心研判</span>
                </button>
                <button
                  type="button"
                  className={`policy-reader-tab-btn ${activeTab === 'document' ? 'is-active' : ''}`}
                  onClick={() => setActiveTab('document')}
                >
                  <Icon name="file-text" size={14} />
                  <span>📄 整理原件全文</span>
                </button>
              </div>

              {activeTab === 'briefing' ? (
                <div className="policy-reader-briefing-panel">
                  {/* 倒计时/申报窗口高能报警栏 */}
                  <div className={`policy-reader-alert-bar is-${deadlineStatus.type}`}>
                    <Icon
                      name={
                        deadlineStatus.type === 'active'
                          ? 'loader'
                          : deadlineStatus.type === 'warning'
                          ? 'alert'
                          : 'calendar'
                      }
                      size={15}
                    />
                    <strong>{deadlineStatus.text}</strong>
                  </div>

                  {/* 核心 Facts 四元网格 */}
                  <section className="policy-reader-facts">
                    <div><span>发布部门</span><strong>{summary.department || '未识别'}</strong></div>
                    <div><span>属地区域</span><strong>{(summary.regions || []).join('、') || '未识别'}</strong></div>
                    <div><span>政策主题</span><strong>{(summary.topics || []).join('、') || '未识别'}</strong></div>
                    <div><span>截止时间</span><strong>{(summary.deadlines || []).join('、') || '未识别'}</strong></div>
                  </section>

                  {/* 智能研判核心卡片墙 */}
                  <div className="policy-reader-cards-grid">
                    {/* 1. 扶持与奖补力度 (Benefits) */}
                    <div className="policy-brief-card is-benefits">
                      <h3>
                        <Icon name="award" size={16} />
                        <span>💰 扶持与奖补力度</span>
                      </h3>
                      {summary.benefits && summary.benefits.length > 0 ? (
                        <ul>
                          {summary.benefits.map((b, i) => (
                            <li key={i}>{b}</li>
                          ))}
                        </ul>
                      ) : (
                        <p className="policy-card-empty">暂未识别到具体奖补、项目资助或返还比例描述。</p>
                      )}
                    </div>

                    {/* 2. 精准申报资格要求 (Requirements) */}
                    <div className="policy-brief-card is-requirements">
                      <h3>
                        <Icon name="check" size={16} />
                        <span>🎯 精准申报资格要求</span>
                      </h3>
                      {summary.requirements && summary.requirements.length > 0 ? (
                        <ul className="policy-checklist">
                          {summary.requirements.map((r, i) => (
                            <li key={i}>
                              <span className="policy-check-icon">✓</span>
                              <span>{r}</span>
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p className="policy-card-empty">暂未提取到企业规模、研发能力等硬性申报前置指标限制。</p>
                      )}
                    </div>
                  </div>

                  {/* 3. 重点扶持企业特征 (Enterprise Types) & 关联重磅条款 (Clauses) */}
                  <div className="policy-brief-row-secondary">
                    {summary.enterprise_types && summary.enterprise_types.length > 0 ? (
                      <div className="policy-brief-subcard">
                        <h4>🏢 重点扶持企业特征</h4>
                        <div className="policy-badge-cloud">
                          {summary.enterprise_types.map((type, i) => (
                            <span key={i} className="policy-pill-badge">{type}</span>
                          ))}
                        </div>
                      </div>
                    ) : null}

                    {summary.clauses && summary.clauses.length > 0 ? (
                      <div className="policy-brief-subcard">
                        <h4>📜 关联重点法条/条款摘要</h4>
                        <ul className="policy-clauses-list">
                          {summary.clauses.map((clause, i) => (
                            <li key={i}>
                              <blockquote>{clause}</blockquote>
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null}
                  </div>
                </div>
              ) : (
                <div className="policy-reader-document-panel">
                  <section className="policy-reader-markdown" dangerouslySetInnerHTML={{ __html: html }} />
                </div>
              )}
            </section>
          )}
        </div>
      </article>
    </div>,
    window.document.body
  );
}

export default function PolicyGraphPage() {
  const containerRef = useRef(null);
  const rendererRef = useRef(null);
  // 聊焦交互用 ref 而不用 state：Sigma reducer 闭包在构造时 capture，需要读最新值、由 setSelectedNodeId / hover 事件同步 + refresh
  const selectedNodeRef = useRef('');
  const hoveredNodeRef = useRef('');
  const [graphData, setGraphData] = useState({ nodes: [], edges: [], evidence: [], documents: [] });
  const [loading, setLoading] = useState(true);
  const [collecting, setCollecting] = useState(false);
  const [queryCollecting, setQueryCollecting] = useState(false);
  const [error, setError] = useState('');
  const [batchResult, setBatchResult] = useState(null);
  const [search, setSearch] = useState('');
  // P0-1 audit: search 加 300ms debounce，避免每键触发 visibleGraph 重算 → Sigma kill/重建 → FA2+Noverlap+Louvain 重跑（100+ 节点下每键 200-500ms 卡顿）
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [collectorDockOpen, setCollectorDockOpen] = useState(false);
  const [relationFilters, setRelationFilters] = useState(DEFAULT_RELATION_FILTERS);
  const [sidebarTab, setSidebarTab] = useState('documents'); // 'documents' | 'relations'
  const [selectedNodeId, setSelectedNodeId] = useState('');
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [sourceStackExpanded, setSourceStackExpanded] = useState(false);
  const [legendData, setLegendData] = useState([]);
  const [reader, setReader] = useState({ open: false, loading: false, error: '', record: null });
  const [form, setForm] = useState({ url: '', title: '', region: '', tags: 'AI大模型,政策' });
  const [queryForm, setQueryForm] = useState({
    query: '',
    region: '',
    tags: 'AI大模型,政策',
    includeWechat: false,
  });

  const [deleting, setDeleting] = useState('');
  const [deduping, setDeduping] = useState(false);

  async function handleDelete(docId, event) {
    event.stopPropagation();
    if (!window.confirm('确定删除该政策文件？删除后无法恢复。')) return;
    setDeleting(docId);
    try {
      await api.delete(`/policies/${encodeURIComponent(docId)}`);
      await loadGraph();
    } catch (err) {
      setError(err?.response?.data?.detail || err?.message || '删除失败');
    } finally {
      setDeleting('');
    }
  }

  async function handleDedupe() {
    if (deduping) return;
    setDeduping(true);
    try {
      const preview = await api.post('/policies/dedupe?dry_run=true');
      const { group_count = 0, duplicate_count = 0, groups = [] } = preview.data || {};
      if (!duplicate_count) {
        window.alert('未发现重复政策，无需清理。');
        return;
      }
      const reasonLabel = { url: '同URL', content: '同内容', title: '同标题' };
      const breakdown = groups.reduce((acc, g) => {
        const key = reasonLabel[g.reason] || g.reason;
        acc[key] = (acc[key] || 0) + g.duplicates.length;
        return acc;
      }, {});
      const breakdownText = Object.entries(breakdown).map(([k, v]) => `${k} ${v} 条`).join(' · ');
      const ok = window.confirm(
        `检测到 ${group_count} 组重复政策，共 ${duplicate_count} 条可清理\n（${breakdownText}）\n\n将保留每组中内容最完整的版本。确认清理？`
      );
      if (!ok) return;
      const resp = await api.post('/policies/dedupe');
      window.alert(`已清理 ${resp.data?.removed_count ?? 0} 条重复政策`);
      await loadGraph();
    } catch (err) {
      window.alert('清理失败：' + (err?.response?.data?.detail || err?.message || '未知错误'));
    } finally {
      setDeduping(false);
    }
  }

  const evidenceByDocumentId = useMemo(() => {
    const grouped = new Map();
    for (const item of graphData.evidence || []) {
      const documentId = item.document_id;
      if (!documentId) continue;
      if (!grouped.has(documentId)) grouped.set(documentId, []);
      grouped.get(documentId).push(item);
    }
    return grouped;
  }, [graphData.evidence]);

  const nodeById = useMemo(() => {
    return new Map((graphData.nodes || []).map((node) => [node.id, node]));
  }, [graphData.nodes]);
  const documentIdByNodeId = useMemo(() => buildNodeDocumentLookup(graphData), [graphData]);
  const relationEdges = useMemo(() => {
    return (graphData.edges || []).filter((edge) => isRelationEdge(edge));
  }, [graphData.edges]);
  const relationTypes = useMemo(() => {
    const registryTypes = Object.keys(graphData.relation_registry || {});
    return registryTypes.length ? registryTypes : Object.keys(RELATION_EDGE_STYLES);
  }, [graphData.relation_registry]);
  const policyTitleByNodeId = useMemo(() => {
    return new Map(
      (graphData.nodes || [])
        .filter((node) => node.type === 'PolicyDocument')
        .map((node) => [node.id, node.label || node.document_id || node.id])
    );
  }, [graphData.nodes]);

  const filters = useMemo(() => ({
    search: debouncedSearch,
    relationFilters,
  }), [debouncedSearch, relationFilters]);

  const visibleGraph = useMemo(() => buildVisibleGraph(graphData, filters), [graphData, filters]);
  const visibleRelationEdges = useMemo(() => {
    return visibleGraph.edges.filter((edge) => isRelationEdge(edge));
  }, [visibleGraph.edges]);
  const selectedNode = selectedNodeId ? nodeById.get(selectedNodeId) : null;
  const selectedDocumentId = selectedNode?.document_id || documentIdByNodeId.get(selectedNodeId) || '';

  async function loadGraph({ signal } = {}) {
    setLoading(true);
    setError('');
    try {
      const resp = await api.get('/policies/graph', { signal });
      setGraphData(resp.data || { nodes: [], edges: [], evidence: [], documents: [] });
    } catch (err) {
      // P3-1 audit: React 18 Strict Mode dev 双 mount 触发 abort 时静默退出，不弹错
      if (err?.name === 'CanceledError' || err?.code === 'ERR_CANCELED' || err?.name === 'AbortError') return;
      const status = err?.response?.status;
      const detail = err?.response?.data?.detail;
      setError(
        status === 404
          ? '政策图谱接口未加载。请重启后端服务后刷新页面。'
          : detail || err?.message || '政策图谱加载失败'
      );
    } finally {
      // 已被新一轮请求 abort 的话，让新一轮 loadGraph 自己管 loading 状态（不用 return in finally，避免 no-unsafe-finally）
      if (!signal?.aborted) {
        setLoading(false);
      }
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    loadGraph({ signal: controller.signal });
    return () => controller.abort();
  }, []);

  // P0-1 audit: search debounce — 300ms 内连续输入只触发一次 visibleGraph 重算
  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedSearch(search), 300);
    return () => window.clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    if (!containerRef.current) return;
    if (rendererRef.current) {
      rendererRef.current.kill();
      rendererRef.current = null;
    }

    const sigmaGraph = buildSigmaGraph(visibleGraph.nodes, visibleGraph.edges);

    // 从 community attribute 聚合 Legend 数据：每个 community 的颜色、节点数、代表性标签
    const communityStats = new Map();
    sigmaGraph.forEachNode((nodeKey, attrs) => {
      const comm = attrs.community;
      if (typeof comm !== 'number') return;
      if (attrs.domainType === 'IssuerHub') return;
      if (!communityStats.has(comm)) {
        communityStats.set(comm, { id: comm, color: attrs.color, count: 0, samples: [] });
      }
      const stat = communityStats.get(comm);
      stat.count += 1;
      if (stat.samples.length < 2) {
        const cleanLabel = String(attrs.label || '').replace(/[《》]/g, '').trim();
        if (cleanLabel) stat.samples.push(shortText(cleanLabel, 14));
      }
    });
    setLegendData(
      Array.from(communityStats.values())
        .sort((a, b) => b.count - a.count)
        .slice(0, 6)
    );

    const renderer = new Sigma(sigmaGraph, containerRef.current, {
      ...SIGMA_BASE_SETTINGS,
      // 聊焦交互: selected/hover 节点及其邻居保持原色，焦点节点放大 1.4x，其余节点/边弱化为背景
      nodeReducer: (node, data) => {
        const focus = selectedNodeRef.current || hoveredNodeRef.current;
        if (!focus || !sigmaGraph.hasNode(focus)) return data;
        if (node === focus) return { ...data, highlighted: true, size: data.size * 1.4, zIndex: 2 };
        if (sigmaGraph.areNeighbors(focus, node)) return { ...data, zIndex: 1 };
        return { ...data, label: '', color: '#e2e8f0', zIndex: 0 };
      },
      edgeReducer: (edge, data) => {
        const focus = selectedNodeRef.current || hoveredNodeRef.current;
        if (!focus || !sigmaGraph.hasNode(focus)) return data;
        const [source, target] = sigmaGraph.extremities(edge);
        if (source === focus || target === focus) return data;
        return { ...data, color: 'rgba(148, 163, 184, 0.10)' };
      },
    });
    const graph = renderer.getGraph();
    const elasticVelocity = new Map(graph.nodes().map((node) => [node, { x: 0, y: 0 }]));
    let elasticFrame = 0;
    let elasticUntil = 0;
    let draggedNode = null;
    let didDragNode = false;
    let suppressNextClick = false;
    let dragStartViewport = null;
    const setCanvasCursor = (cursor) => {
      if (containerRef.current) containerRef.current.style.cursor = cursor;
    };
    const openReaderForGraphNode = (node) => {
      setSelectedNodeId(node);
      const documentId = documentIdByNodeId.get(node);
      if (documentId) openPolicyReader(documentId);
    };
    const findNearbyNode = (event) => {
      if (!event) return '';
      let nearestNode = '';
      let nearestDistance = Number.POSITIVE_INFINITY;
      graph.forEachNode((node, attrs) => {
        const position = renderer.graphToViewport({ x: attrs.x, y: attrs.y });
        const dx = event.x - position.x;
        const dy = event.y - position.y;
        const hitRadius = Math.max(18, (attrs.size || 10) * 1.8);
        const labelWidth = Math.min(190, 22 + String(attrs.label || '').length * 7);
        const hitsCircle = dx * dx + dy * dy <= hitRadius * hitRadius;
        const hitsLabel = dx >= -hitRadius && dx <= labelWidth && Math.abs(dy) <= 16;
        if (!hitsCircle && !hitsLabel) return;
        const distance = Math.hypot(dx, dy);
        if (distance < nearestDistance) {
          nearestNode = node;
          nearestDistance = distance;
        }
      });
      return nearestNode;
    };
    const nodeDegree = (node) => {
      try {
        return graph.degree(node) || 1;
      } catch {
        return 1;
      }
    };
    const applyElasticForce = (node, x, y) => {
      const velocity = elasticVelocity.get(node);
      if (!velocity || node === draggedNode) return;
      const mass = 1 + Math.sqrt(nodeDegree(node)) * 0.16;
      velocity.x += x / mass;
      velocity.y += y / mass;
    };
    const runElasticFrame = () => {
      elasticFrame = 0;
      const nodes = graph.nodes();
      const positions = new Map(nodes.map((node) => [node, graph.getNodeAttributes(node)]));
      let energy = 0;

      for (let i = 0; i < nodes.length; i += 1) {
        for (let j = i + 1; j < nodes.length; j += 1) {
          const source = positions.get(nodes[i]);
          const target = positions.get(nodes[j]);
          if (!source || !target) continue;
          const dx = source.x - target.x;
          const dy = source.y - target.y;
          const distSq = Math.max(0.1, dx * dx + dy * dy);
          if (distSq > 5.8) continue;
          const dist = Math.sqrt(distSq);
          const force = 0.0038 / distSq;
          const fx = (dx / dist) * force;
          const fy = (dy / dist) * force;
          applyElasticForce(nodes[i], fx, fy);
          applyElasticForce(nodes[j], -fx, -fy);
        }
      }

      graph.forEachEdge((edge, attrs, source, target) => {
        const sourcePos = positions.get(source);
        const targetPos = positions.get(target);
        if (!sourcePos || !targetPos) return;
        const dx = targetPos.x - sourcePos.x;
        const dy = targetPos.y - sourcePos.y;
        const dist = Math.max(0.05, Math.hypot(dx, dy));
        const desired = edgeSpringLength(attrs.relationType || attrs.type);
        const force = (dist - desired) * 0.018;
        const fx = (dx / dist) * force;
        const fy = (dy / dist) * force;
        applyElasticForce(source, fx, fy);
        applyElasticForce(target, -fx, -fy);
      });

      nodes.forEach((node) => {
        if (node === draggedNode) return;
        const attrs = graph.getNodeAttributes(node);
        const velocity = elasticVelocity.get(node);
        if (!attrs || !velocity) return;
        velocity.x += -attrs.x * 0.0014;
        velocity.y += -attrs.y * 0.0014;
        velocity.x *= 0.86;
        velocity.y *= 0.86;
        if (Math.abs(velocity.x) < 0.0005) velocity.x = 0;
        if (Math.abs(velocity.y) < 0.0005) velocity.y = 0;
        energy += Math.abs(velocity.x) + Math.abs(velocity.y);
        if (!velocity.x && !velocity.y) return;
        graph.mergeNodeAttributes(node, {
          x: attrs.x + velocity.x,
          y: attrs.y + velocity.y,
        });
      });

      if (performance.now() < elasticUntil || energy > 0.012) {
        elasticFrame = window.requestAnimationFrame(runElasticFrame);
      }
    };
    const startElasticMotion = (duration = 1800) => {
      elasticUntil = Math.max(elasticUntil, performance.now() + duration);
      if (!elasticFrame) elasticFrame = window.requestAnimationFrame(runElasticFrame);
    };
    const setNeighborhoodHighlight = (node, highlighted) => {
      const touched = new Set([node]);
      graph.forEachNeighbor(node, (neighbor) => touched.add(neighbor));
      touched.forEach((id) => {
        if (graph.hasNode(id)) graph.setNodeAttribute(id, 'highlighted', highlighted);
      });
    };

    startElasticMotion(900);

    renderer.on('enterNode', ({ node }) => {
      if (!draggedNode) setCanvasCursor('grab');
      hoveredNodeRef.current = node;
      renderer.refresh();
    });
    renderer.on('leaveNode', () => {
      if (!draggedNode) setCanvasCursor('');
      hoveredNodeRef.current = '';
      renderer.refresh();
    });
    renderer.on('downNode', ({ node, event, preventSigmaDefault }) => {
      draggedNode = node;
      didDragNode = false;
      dragStartViewport = { x: event.x, y: event.y };
      setNeighborhoodHighlight(node, true);
      renderer.getCamera().disable();
      if (!renderer.getCustomBBox()) renderer.setCustomBBox(renderer.getBBox());
      setCanvasCursor('grabbing');
      startElasticMotion(4800);
      preventSigmaDefault();
      event.preventSigmaDefault();
      event.original.preventDefault();
      event.original.stopPropagation();
    });
    renderer.on('moveBody', ({ event, preventSigmaDefault }) => {
      if (!draggedNode) return;
      if (dragStartViewport) {
        const dx = event.x - dragStartViewport.x;
        const dy = event.y - dragStartViewport.y;
        didDragNode = didDragNode || (dx * dx + dy * dy > 16);
      } else {
        didDragNode = true;
      }
      const position = renderer.viewportToGraph({ x: event.x, y: event.y });
      graph.setNodeAttribute(draggedNode, 'x', position.x);
      graph.setNodeAttribute(draggedNode, 'y', position.y);
      startElasticMotion(1200);
      preventSigmaDefault();
      event.preventSigmaDefault();
      event.original.preventDefault();
      event.original.stopPropagation();
    });
    const endNodeDrag = ({ openWhenStatic = false } = {}) => {
      if (!draggedNode) return;
      const releasedNode = draggedNode;
      const shouldOpenReader = openWhenStatic && !didDragNode;
      setNeighborhoodHighlight(releasedNode, false);
      renderer.getCamera().enable();
      suppressNextClick = didDragNode || shouldOpenReader;
      draggedNode = null;
      didDragNode = false;
      dragStartViewport = null;
      setCanvasCursor('');
      startElasticMotion(1800);
      if (shouldOpenReader) openReaderForGraphNode(releasedNode);
      window.setTimeout(() => {
        suppressNextClick = false;
      }, 0);
    };
    renderer.on('upNode', () => endNodeDrag({ openWhenStatic: true }));
    renderer.on('upStage', () => endNodeDrag({ openWhenStatic: false }));
    renderer.on('clickNode', ({ node }) => {
      if (suppressNextClick) return;
      openReaderForGraphNode(node);
    });
    // 双击节点: camera 动画拉近+居中，探索增强
    renderer.on('doubleClickNode', ({ node, event }) => {
      event.preventSigmaDefault();
      const display = renderer.getNodeDisplayData(node);
      if (!display) return;
      renderer.getCamera().animate(
        { x: display.x, y: display.y, ratio: 0.4 },
        { duration: 600 }
      );
    });
    renderer.on('clickStage', ({ event }) => {
      if (suppressNextClick) return;
      const nearbyNode = findNearbyNode(event);
      if (nearbyNode) {
        openReaderForGraphNode(nearbyNode);
        return;
      }
      setSelectedNodeId('');
    });
    rendererRef.current = renderer;

    return () => {
      if (elasticFrame) window.cancelAnimationFrame(elasticFrame);
      renderer.kill();
      rendererRef.current = null;
    };
  }, [visibleGraph, documentIdByNodeId]);

  useEffect(() => {
    setSourceStackExpanded(false);
  }, [selectedDocumentId]);

  // 同步 selectedNodeId 到 ref + 触发 Sigma refresh，让 nodeReducer/edgeReducer 读到最新焦点
  useEffect(() => {
    selectedNodeRef.current = selectedNodeId;
    rendererRef.current?.refresh();
  }, [selectedNodeId]);

  async function openPolicyReader(documentId, event) {
    event?.preventDefault();
    event?.stopPropagation();
    if (!documentId) return;
    setReader({ open: true, loading: true, error: '', record: null });
    try {
      const resp = await api.get(`/policies/${encodeURIComponent(documentId)}`);
      setReader({ open: true, loading: false, error: '', record: resp.data || null });
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setReader({
        open: true,
        loading: false,
        error: detail || err?.message || '政策自动整理稿读取失败',
        record: null,
      });
    }
  }

  async function handleCollect(event) {
    event.preventDefault();
    if (!form.url.trim()) return;
    setCollecting(true);
    setError('');
    try {
      await api.post('/policies/collect', {
        url: form.url.trim(),
        title: form.title.trim() || undefined,
        region: form.region.trim() || undefined,
        tags: form.tags.split(',').map((tag) => tag.trim()).filter(Boolean),
        sourceType: 'web',
        maxChars: 60000,
      });
      setForm((prev) => ({ ...prev, url: '', title: '' }));
      await loadGraph();
    } catch (err) {
      const status = err?.response?.status;
      const detail = err?.response?.data?.detail;
      setError(
        status === 404
          ? '政策收集接口未加载。请重启后端服务后再收集。'
          : detail || err?.message || '政策收集失败'
      );
    } finally {
      setCollecting(false);
    }
  }

  async function handleCollectQuery(event) {
    event.preventDefault();
    if (!queryForm.query.trim()) return;
    setCollectorDockOpen(true);
    setQueryCollecting(true);
    setBatchResult(null);
    setError('');
    try {
      const resp = await api.post('/policies/collect-query', {
        query: queryForm.query.trim(),
        region: queryForm.region.trim() || undefined,
        tags: queryForm.tags.split(',').map((tag) => tag.trim()).filter(Boolean),
        maxResults: 8,
        maxCollect: 5,
        includeWechat: queryForm.includeWechat,
      });
      setBatchResult(resp.data || null);
      await loadGraph();
    } catch (err) {
      const status = err?.response?.status;
      const detail = err?.response?.data?.detail;
      setError(
        status === 404
          ? '政策需求收集接口未加载。请重启后端服务后再收集。'
          : detail || err?.message || '政策需求收集失败'
      );
    } finally {
      setQueryCollecting(false);
    }
  }

  const documents = graphData.documents || [];
  
  // 自定义“省、市、时间、政策文件”四级地缘政务层级树
  const documentGeoTree = useMemo(() => {
    const tree = {}; // { provinceName: { cityName: { yearName: [doc, doc] } } }

    const MUNICIPALITIES = new Set(['北京市', '上海市', '天津市', '重庆市']);
    const HUNAN_CITIES = new Set([
      '长沙市', '株洲市', '湘潭市', '衡阳市', '邵阳市', '岳阳市',
      '常德市', '张家界市', '益阳市', '郴州市', '永州市', '怀化市',
      '娄底市', '湘西土家族苗族自治州', '湘西州',
    ]);
    const CITY_TO_PROVINCE = new Map([
      ['深圳市', '广东省'], ['广州市', '广东省'], ['珠海市', '广东省'], ['佛山市', '广东省'], ['东莞市', '广东省'],
      ['白银市', '甘肃省'], ['兰州市', '甘肃省'],
      ['信阳市', '河南省'], ['郑州市', '河南省'], ['洛阳市', '河南省'],
      ['杭州市', '浙江省'], ['宁波市', '浙江省'], ['温州市', '浙江省'],
      ['南京市', '江苏省'], ['苏州市', '江苏省'], ['无锡市', '江苏省'],
      ['武汉市', '湖北省'], ['成都市', '四川省'], ['西安市', '陕西省'],
      ['济南市', '山东省'], ['青岛市', '山东省'], ['合肥市', '安徽省'],
      ['福州市', '福建省'], ['厦门市', '福建省'], ['南昌市', '江西省'],
      ...Array.from(HUNAN_CITIES, (cityName) => [cityName, '湖南省']),
    ]);
    const normCity = (r) => (r && !r.endsWith('市') && !r.endsWith('州') ? `${r}市` : r);

    documents.forEach((doc) => {
      const regions = (doc.regions || []).map((r) => String(r || '').trim()).filter(Boolean);
      let province = '其他省';
      let city = '省本级';
      const normalizedCities = regions.map(normCity);

      if (regions.some(r => ['全国', '中央', '国家'].includes(r))) {
        province = '全国/中央';
        city = '中央部门';
      }
      else {
        const pMatch = regions.find(r => r.endsWith('省'));
        const muni = normalizedCities.find(r => MUNICIPALITIES.has(r));
        const mappedCity = normalizedCities.find(r => CITY_TO_PROVINCE.has(r));
        const cMatch = normalizedCities.find(r => r.endsWith('市') && !MUNICIPALITIES.has(r));
        if (pMatch) {
          province = pMatch;
          const cityInProvince = normalizedCities.find(r => CITY_TO_PROVINCE.get(r) === pMatch);
          if (cityInProvince) {
            city = cityInProvince;
          } else if (pMatch !== '湖南省' && cMatch && !CITY_TO_PROVINCE.has(cMatch)) {
            city = cMatch;
          }
        } else if (muni) {
          province = muni;
          city = '直辖市本级';
        } else if (mappedCity) {
          province = CITY_TO_PROVINCE.get(mappedCity);
          city = mappedCity;
        } else if (cMatch) {
          city = cMatch;
        }
      }

      // 3. 识别年份归属
      const year = yearOf(doc.published_at || doc.collected_at) || '未知年份';
      const yearLabel = year.endsWith('年') ? year : `${year}年`;

      // 4. 塞入 Tree (按省、市、年份字母排序)
      if (!tree[province]) tree[province] = {};
      if (!tree[province][city]) tree[province][city] = {};
      if (!tree[province][city][yearLabel]) tree[province][city][yearLabel] = [];
      tree[province][city][yearLabel].push(doc);
    });

    return tree;
  }, [documents]);
  const filteredDocuments = documents.filter((doc) => {
    const searchKey = search.trim().toLowerCase();
    return !searchKey
      || String(doc.title || '').toLowerCase().includes(searchKey)
      || (doc.regions || []).some((r) => String(r).toLowerCase().includes(searchKey))
      || String(doc.policy_type || '').toLowerCase().includes(searchKey)
      || (doc.topics || []).some((t) => String(t).toLowerCase().includes(searchKey));
  });
  const sortedDocuments = [...filteredDocuments].sort((a, b) => {
    const da = String(a.published_at || a.collected_at || '');
    const db = String(b.published_at || b.collected_at || '');
    return db.localeCompare(da);
  });
  const documentNodeByDocumentId = new Map(
    (graphData.nodes || [])
      .filter((node) => node.type === 'PolicyDocument' && node.document_id)
      .map((node) => [node.document_id, node.id])
  );
  const relationStats = graphData.relation_stats || {};
  const documentById = new Map(documents.map((doc) => [doc.id, doc]));
  const documentByNodeId = new Map(
    (graphData.nodes || [])
      .filter((node) => node.type === 'PolicyDocument' && node.document_id && documentById.has(node.document_id))
      .map((node) => [node.id, documentById.get(node.document_id)])
  );
  const relationNodeText = (nodeId) => policyTitleByNodeId.get(nodeId) || nodeById.get(nodeId)?.label || nodeId;
  const relationEdgeDate = (edge) => {
    const doc = documentByNodeId.get(edge.source) || documentByNodeId.get(edge.target);
    return dateOf(doc?.published_at || doc?.collected_at || '');
  };
  const relationTreeGroups = relationTypes.map((type) => {
    const enabled = relationFilters.types?.[type] !== false;
    const edgesForType = visibleRelationEdges.filter((edge) => edge.type === type).slice(0, 16);
    const bucketMap = new Map();
    for (const edge of edgesForType) {
      const date = relationEdgeDate(edge);
      if (!bucketMap.has(date)) bucketMap.set(date, []);
      bucketMap.get(date).push(edge);
    }
    return {
      type,
      label: relationLabel(type, graphData.relation_registry),
      count: relationStats[type] || 0,
      enabled,
      buckets: Array.from(bucketMap, ([date, edges]) => ({ date, edges }))
        .sort((left, right) => right.date.localeCompare(left.date)),
    };
  });
  const openRelationEdge = (edge) => {
    const policyNodeId = [edge.source, edge.target].find((nodeId) => nodeById.get(nodeId)?.type === 'PolicyDocument');
    if (!policyNodeId) return;
    setSelectedNodeId(policyNodeId);
    const documentId = documentIdByNodeId.get(policyNodeId);
    if (documentId) openPolicyReader(documentId);
  };
  const toggleSidebarCollapsed = () => setSidebarCollapsed((value) => !value);
  const handleSidebarToggleKeyDown = (event) => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    toggleSidebarCollapsed();
  };

  // 政策文件卡片渲染（在树状目录里复用，避免重复 JSX）
  const renderPolicyDocCard = (doc) => {
    const nodeId = documentNodeByDocumentId.get(doc.id) || '';
    const isActive = selectedDocumentId === doc.id;
    const docEvidence = evidenceByDocumentId.get(doc.id) || [];
    const isDeleting = deleting === doc.id;

    // 按 domain 聚合来源，检查是否是单一来源
    const groupedEvidence = groupEvidenceBySource(docEvidence);
    const hasMultipleSources = groupedEvidence.length > 1;

    // 右侧 Metadata：只留 MM-DD。地区不再显示——树本身已按省/市分组，重复展示是冗余
    const dateStr = doc.published_at ? dateOf(doc.published_at).slice(5) : '';

    return (
      <div className={`policy-doc-node ${isActive ? 'is-active' : ''}`} key={doc.id}>
        <div className="policy-doc-item-row">
          <button
            className={`policy-doc-item ${isActive ? 'is-active' : ''}`}
            onClick={() => {
              setSelectedNodeId(nodeId);
              openPolicyReader(doc.id);
            }}
          >
            <strong>{shortText(doc.title, 42)}</strong>
            {dateStr ? <small>{dateStr}</small> : null}
          </button>
          <div className="policy-doc-card-actions">
            <button
              className="policy-doc-delete-btn"
              type="button"
              onClick={(e) => handleDelete(doc.id, e)}
              disabled={isDeleting}
              title="删除该政策"
              aria-label="删除该政策"
            >
              <Icon name={isDeleting ? 'loader' : 'trash'} size={12} />
            </button>
          </div>
        </div>
        {isActive && hasMultipleSources ? (
          <DocumentSourceStack
            evidence={docEvidence}
            documentId={doc.id}
            expanded={sourceStackExpanded}
            onToggleExpand={() => setSourceStackExpanded((value) => !value)}
            onOpenReader={openPolicyReader}
          />
        ) : null}
      </div>
    );
  };

  // 年份折叠渲染（在省/市层级下复用）
  const renderYearFolder = (keyBase, yearLabel, docs) => (
    <details
      className="policy-tree-folder policy-tree-year-folder"
      key={`${keyBase}:${yearLabel}`}
    >
      <summary className="policy-tree-folder-summary">
        <Icon name="chevron-right" size={13} />
        <span>{yearLabel}</span>
        <em>{docs.length}</em>
      </summary>
      <div className="policy-tree-children">
        {docs.map(renderPolicyDocCard)}
      </div>
    </details>
  );

  return (
    <div className="policy-graph-page">
      <section className={`policy-workspace ${sidebarCollapsed ? 'is-sidebar-collapsed' : ''}`}>
        <button
          className="policy-sidebar-toggle"
          type="button"
          onMouseDown={(event) => {
            event.preventDefault();
            toggleSidebarCollapsed();
          }}
          onTouchStart={(event) => {
            event.preventDefault();
            toggleSidebarCollapsed();
          }}
          onKeyDown={handleSidebarToggleKeyDown}
          title={sidebarCollapsed ? '展开左侧面板' : '折叠左侧面板'}
          aria-label={sidebarCollapsed ? '展开左侧面板' : '折叠左侧面板'}
        >
          <Icon name={sidebarCollapsed ? 'chevron-right' : 'chevron-left'} size={16} />
        </button>

        <aside className="policy-sidebar">
          <div className="policy-sidebar-head">
            <div>
              <div className="eyebrow">POLICY KNOWLEDGE GRAPH</div>
              <h1>政策网格库</h1>
              <p>政策文件和分类筛选集中在左侧；政策收集器沉到底部，图谱始终保持全局视野。</p>
            </div>
          </div>

          <div className="policy-stat-row">
            <StatCard label="政策文件" value={documents.length} />
            <StatCard label="图谱节点" value={(graphData.nodes || []).length} />
            <StatCard label="脉络关系" value={relationEdges.length} />
          </div>

          {error ? <div className="policy-error"><Icon name="alert-triangle" /> {error}</div> : null}

          {/* 选项卡式导航（Redesigned Tabs） */}
          <div className="policy-sidebar-tabs">
            <button
              className={`policy-tab-btn ${sidebarTab === 'documents' ? 'is-active' : ''}`}
              type="button"
              onClick={() => setSidebarTab('documents')}
            >
              <Icon name="file-text" size={13} />
              <span>政策文件</span>
              <em className="policy-tab-badge">{filteredDocuments.length}</em>
            </button>
            <button
              className={`policy-tab-btn ${sidebarTab === 'relations' ? 'is-active' : ''}`}
              type="button"
              onClick={() => setSidebarTab('relations')}
            >
              <Icon name="git-branch" size={13} />
              <span>脉络关联</span>
              <em className="policy-tab-badge">{visibleRelationEdges.length}</em>
            </button>
          </div>

          {/* 统一视图面板（Tab Panel Wrapper） */}
          <div className="policy-sidebar-panel-wrapper">
            {sidebarTab === 'documents' ? (
              <div className="policy-list-card">
                <div className="search-box policy-doc-search">
                  <Icon name="search" size={14} />
                  <input
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="搜索政策标题 / 地区 / 主题"
                    aria-label="搜索政策文件"
                  />
                  {search ? (
                    <button
                      className="policy-doc-search-clear"
                      type="button"
                      onClick={() => setSearch('')}
                      aria-label="清除搜索"
                    >
                      <Icon name="x" size={12} />
                    </button>
                  ) : null}
                  <button
                    className="policy-doc-dedupe-btn"
                    type="button"
                    onClick={handleDedupe}
                    disabled={deduping}
                    title="识别并清理重复政策（保留内容最完整的版本）"
                    aria-label="清理重复政策"
                  >
                    <Icon name={deduping ? 'loader' : 'trash'} size={12} />
                    <span>{deduping ? '清理中…' : '清理重复'}</span>
                  </button>
                </div>
                <div className="policy-doc-tree" aria-label="政策地缘树">
                  {documents.length === 0 && !loading ? (
                    <div className="policy-empty-inline">暂无政策文件。先用收集器保存一个政策链接。</div>
                  ) : null}
                  {search.trim() ? (
                    sortedDocuments.length === 0 ? (
                      <div className="policy-empty-inline">没有匹配的政策文件。</div>
                    ) : (
                      <div className="policy-doc-flat-list">
                        {sortedDocuments.map(renderPolicyDocCard)}
                      </div>
                    )
                  ) : (
                    Object.entries(documentGeoTree).map(([province, cities]) => {
                      const totalDocs = Object.values(cities).reduce(
                        (acc, years) => acc + Object.values(years).reduce((sum, docs) => sum + docs.length, 0),
                        0,
                      );
                      return (
                        <details className="policy-tree-folder" key={province} open>
                          <summary className="policy-tree-folder-summary">
                            <Icon name="map-pin" size={13} />
                            <span>{province}</span>
                            <em>{totalDocs}</em>
                          </summary>
                          <div className="policy-tree-children">
                            {Object.entries(cities).map(([city, years]) => {
                              const cityDocsCount = Object.values(years).reduce((acc, docs) => acc + docs.length, 0);
                              return (
                                <details className="policy-tree-folder" key={city} open>
                                  <summary className="policy-tree-folder-summary">
                                    <Icon name="chevron-right" size={13} />
                                    <span>{city}</span>
                                    <em>{cityDocsCount}</em>
                                  </summary>
                                  <div className="policy-tree-children">
                                    {Object.entries(years).map(([yearLabel, docs]) => (
                                      renderYearFolder(city, yearLabel, docs)
                                    ))}
                                  </div>
                                </details>
                              );
                            })}
                          </div>
                        </details>
                      );
                    })
                  )}
                </div>
              </div>
            ) : (
              <div className="policy-list-card">
                <div className="policy-tree-controls" style={{ marginBottom: '10px' }}>
                  <select
                    value={relationFilters.minConfidence}
                    onChange={(event) => setRelationFilters((prev) => ({ ...prev, minConfidence: Number(event.target.value) }))}
                    aria-label="按关系置信度筛选"
                    style={{ width: '100%', height: '34px' }}
                  >
                    <option value={0}>全部强度</option>
                    <option value={0.55}>强度 0.55+</option>
                    <option value={0.7}>强度 0.70+</option>
                    <option value={0.85}>强度 0.85+</option>
                  </select>
                </div>
                <div className="policy-tree-list">
                  {relationTreeGroups.map((group) => (
                    <details className={`policy-tree-folder ${group.enabled ? '' : 'is-muted'}`} key={group.type} open={group.enabled}>
                      <summary className="policy-tree-folder-summary">
                        <Icon name="chevron-right" size={13} />
                        <input
                          type="checkbox"
                          checked={group.enabled}
                          onClick={(event) => event.stopPropagation()}
                          onChange={(event) => {
                            setRelationFilters((prev) => ({
                              ...prev,
                              types: { ...prev.types, [group.type]: event.target.checked },
                            }));
                          }}
                          aria-label={`显示${group.label}`}
                        />
                        <span>{group.label}</span>
                        <em>{group.count}</em>
                      </summary>
                      {group.enabled && group.buckets.length ? group.buckets.map((bucket) => (
                        <details className="policy-tree-folder policy-tree-date-folder" key={`${group.type}:${bucket.date}`} open>
                          <summary className="policy-tree-date-summary">
                            <Icon name="chevron-right" size={13} />
                            <span>{bucket.date}</span>
                            <em>{bucket.edges.length}</em>
                          </summary>
                          <div className="policy-tree-children">
                            {bucket.edges.map((edge) => {
                              const reasons = relationReasons(edge);
                              const sourceText = relationNodeText(edge.source);
                              const targetText = relationNodeText(edge.target);
                              const policyNodeId = [edge.source, edge.target].find((nodeId) => nodeById.get(nodeId)?.type === 'PolicyDocument');
                              const isActive = selectedNodeId && selectedNodeId === policyNodeId;
                              return (
                                <button
                                  className={`policy-tree-file ${isActive ? 'is-active' : ''}`}
                                  key={edge.id || `${edge.source}:${edge.target}:${edge.type}`}
                                  type="button"
                                  onClick={() => openRelationEdge(edge)}
                                >
                                  <span className="policy-tree-file-main">
                                    <strong>{shortText(sourceText, 32)}</strong>
                                    <small>{shortText(targetText, 32)}</small>
                                    <span>
                                      {(reasons.length ? reasons.slice(0, 2) : ['地区、类型、时间综合推断']).map((reason) => (
                                        <i key={reason}>{reason}</i>
                                      ))}
                                    </span>
                                  </span>
                                  <span className="policy-tree-tag">{typeof edge.confidence === 'number' ? edge.confidence.toFixed(2) : edge.weight || 'AUTO'}</span>
                                </button>
                              );
                            })}
                          </div>
                        </details>
                      )) : (
                        <div className="policy-tree-empty">{group.enabled ? '暂无满足筛选的关系' : '已隐藏'}</div>
                      )}
                    </details>
                  ))}
                </div>
              </div>
            )}
          </div>

          {/* 快速入库抽屉（Redesigned Collapsible Collector） */}
          <details className="policy-collapsible-collector">
            <summary>
              <span>+ 引入新政策 (支持网页 URL)</span>
              <Icon name="chevron-right" size={14} />
            </summary>
            <form onSubmit={handleCollect}>
              <input value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} placeholder="政策原文 URL" />
              <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="标题提示，可选" />
              <div className="policy-form-grid">
                <input value={form.region} onChange={(e) => setForm({ ...form, region: e.target.value })} placeholder="地区" />
                <input value={form.tags} onChange={(e) => setForm({ ...form, tags: e.target.value })} placeholder="标签，逗号分隔" />
              </div>
              <button className="btn-primary policy-collect-btn" disabled={collecting || !form.url.trim()}>
                {collecting ? '收集中…' : '收集并入图谱'}
              </button>
            </form>
          </details>
        </aside>

        <button
          className="policy-sidebar-rail"
          type="button"
          onMouseDown={(event) => {
            event.preventDefault();
            setSidebarCollapsed(false);
          }}
          onTouchStart={(event) => {
            event.preventDefault();
            setSidebarCollapsed(false);
          }}
          onKeyDown={(event) => {
            if (event.key !== 'Enter' && event.key !== ' ') return;
            event.preventDefault();
            setSidebarCollapsed(false);
          }}
          title="展开政策文件和功能"
          aria-label="展开政策文件和功能"
        >
          <Icon name="graph" size={18} />
          <span>政策网格</span>
          <strong>{documents.length}</strong>
        </button>

        <main className="policy-graph-main">
          <div className="policy-graph-canvas-wrap">
            {loading ? <div className="policy-loading">正在加载政策图谱…</div> : null}
            <div ref={containerRef} className="policy-graph-canvas" />
            {legendData.length > 0 && (
              <div className="policy-graph-legend">
                <div className="policy-graph-legend-title">社区分群</div>
                {legendData.map((g) => (
                  <div key={g.id} className="policy-graph-legend-item">
                    <span className="policy-graph-legend-dot" style={{ background: g.color }} />
                    <span className="policy-graph-legend-count">{g.count}</span>
                    <span className="policy-graph-legend-sample">{g.samples.join(' · ')}</span>
                  </div>
                ))}
              </div>
            )}
            <form
              className={`policy-collector-dock ${collectorDockOpen ? 'is-open' : ''}`}
              onSubmit={handleCollectQuery}
            >
              <button
                className="policy-collector-tab"
                type="button"
                onClick={() => setCollectorDockOpen((value) => !value)}
                aria-expanded={collectorDockOpen}
              >
                <Icon name="plus" size={15} />
                <span>
                  <strong>政策收集器</strong>
                  <em>搜索政策、读取原文、保存 Markdown、生成图谱</em>
                </span>
              </button>
              <div className="policy-collector-body">
                <label className="policy-collector-field policy-collector-field-wide">
                  <span>收集需求</span>
                  <textarea
                    value={queryForm.query}
                    onChange={(e) => setQueryForm({ ...queryForm, query: e.target.value })}
                    placeholder="例如：收集湖南 AI 大模型 算力券 场景创新 2026 申报政策"
                    rows={3}
                  />
                </label>
                <div className="policy-collector-grid">
                  <label className="policy-collector-field">
                    <span>地区</span>
                    <input value={queryForm.region} onChange={(e) => setQueryForm({ ...queryForm, region: e.target.value })} placeholder="可选" />
                  </label>
                  <label className="policy-collector-field">
                    <span>标签</span>
                    <input value={queryForm.tags} onChange={(e) => setQueryForm({ ...queryForm, tags: e.target.value })} placeholder="逗号分隔" />
                  </label>
                </div>
                <div className="policy-collector-inline-tools">
                  <label className="policy-checkbox-row policy-collector-check">
                    <input
                      type="checkbox"
                      checked={queryForm.includeWechat}
                      onChange={(e) => setQueryForm({ ...queryForm, includeWechat: e.target.checked })}
                    />
                    <span>同时尝试公众号搜索</span>
                  </label>
                  <div className="search-box policy-collector-search">
                    <Icon name="search" size={14} />
                    <input
                      value={search}
                      onChange={(e) => setSearch(e.target.value)}
                      placeholder="搜索当前图谱"
                    />
                  </div>
                </div>
                <div className="policy-collector-actions">
                  <button
                    className={`btn-primary policy-collect-btn policy-collector-primary ${queryCollecting ? 'is-loading' : ''}`}
                    disabled={queryCollecting || !queryForm.query.trim()}
                  >
                    <Icon name={queryCollecting ? 'loader' : 'spark'} size={16} />
                    <span>{queryCollecting ? '自动收集中…' : '按需求自动收集'}</span>
                  </button>
                  <button
                    className="btn-secondary policy-collector-clear"
                    type="button"
                    onClick={() => {
                      setSearch('');
                      setQueryForm({ query: '', region: '', tags: 'AI大模型,政策', includeWechat: false });
                      setBatchResult(null);
                    }}
                  >
                    <Icon name="x" size={14} />
                    <span>清空</span>
                  </button>
                </div>
                {batchResult?.summary ? (
                  <div className="policy-batch-result">
                    <strong>本次入库 {batchResult.summary.collected_count} 篇</strong>
                    <span>候选 {batchResult.summary.candidate_count} · 失败 {batchResult.summary.failed_count}</span>
                  </div>
                ) : null}
              </div>
            </form>
          </div>

          {reader.open ? (
            <PolicyReaderOverlay
              record={reader.record}
              loading={reader.loading}
              error={reader.error}
              onClose={() => setReader({ open: false, loading: false, error: '', record: null })}
            />
          ) : null}
        </main>
      </section>
    </div>
  );
}
