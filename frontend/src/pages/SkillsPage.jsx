// src/pages/SkillsPage.jsx — commit 2 wiring (GET /api/skills)
// commit 5h Phase 1 wiring: 真实详情 + 试运行 + 编辑 modal
//
// Schema mapping (backend → proto):
//   description → desc
//   ref_count   → refs
//   mtime_iso   → time
//   uses        → 0  (backend doesn't track usage counter yet; show 0)
//
// 详情 flow:
//   selected skill → GET /api/skills/:id → real prompt / references / metadata
//
// 试运行 flow:
//   navigate('/chat/new?skill=:id') — chat composer's skill menu reads the
//   query param and pre-selects the skill. POST /api/chat/send already
//   accepts skillId, so we don't need a one-shot LLM endpoint just for try-run.
//
// 编辑 flow (commit 5h Phase 1):
//   1. Proto's 编辑 button calls onEdit(skill) — wrapper sets editingId
//   2. Modal reads from skillDetails[editingId] (already lazy-loaded by selection)
//      so we don't double-fetch. Falls back to a one-shot GET if user opened
//      edit before the detail finished loading.
//   3. Save → PUT /api/skills/:id with {name, description, prompt} → refetch
//      skill list (updates name/desc/mtime in sidebar).

import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import api from '../api/client.js';
import { useApi, ApiLoadingShell, ApiErrorShell } from '../hooks/useApi.jsx';
import { SkillsPage as ProtoSkillsPage } from '../_proto_jsx/app-pages.jsx';
import { adaptSkillListItem, mergeSkillDetail } from '../utils/skillsAdapters.js';
import Icon from '../components/Icon.jsx';

function explainError(e) {
  return e?.response?.data?.detail || e?.message || '未知错误';
}

export default function SkillsPage() {
  const navigate = useNavigate();
  const { skillId } = useParams();
  const [selectedId, setSelectedId] = useState(skillId || null);
  const { data, loading, error, refetch } = useApi(
    () => api.get('/skills').then((r) => r.data),
    []
  );
  const skills = useMemo(() => (data?.skills || []).map(adaptSkillListItem), [data]);

  useEffect(() => {
    if (skillId) {
      if (!skills.length) {
        setSelectedId(skillId);
        return;
      }
      const skillExists = skills.some((s) => s.id === skillId);
      if (skillExists) {
        setSelectedId(skillId);
      } else {
        setSelectedId(skills[0].id);
        navigate(`/skills/${encodeURIComponent(skills[0].id)}`, { replace: true });
      }
    } else if (!selectedId && skills.length > 0) {
      setSelectedId(skills[0].id);
    }
  }, [skillId, selectedId, skills, navigate]);

  const { data: detailData, refetch: refetchDetail } = useApi(
    () => selectedId
      ? api.get(`/skills/${encodeURIComponent(selectedId)}`).then((r) => r.data).catch(() => null)
      : Promise.resolve(null),
    [selectedId]
  );

  const skillDetails = useMemo(() => {
    if (!detailData || !selectedId) return {};
    if (detailData.id && detailData.id !== selectedId) return {};
    const summary = skills.find((s) => s.id === selectedId) || { id: selectedId };
    return { [selectedId]: mergeSkillDetail(summary, detailData) };
  }, [detailData, selectedId, skills]);

  const handleSelect = useCallback((id) => {
    setSelectedId(id);
    navigate(`/skills/${encodeURIComponent(id)}`);
  }, [navigate]);

  const handleTest = useCallback((skill) => {
    if (!skill?.id) return;
    navigate(`/chat/new?skill=${encodeURIComponent(skill.id)}`);
  }, [navigate]);

  // ── Edit modal state (commit 5h Phase 1) ────────────────────────
  const [editingId, setEditingId] = useState(null);
  const [editForm, setEditForm] = useState({ name: '', description: '', prompt: '' });
  const [savingEdit, setSavingEdit] = useState(false);
  // Fallback fetch: if user clicked 编辑 before the selection-driven detail
  // load completed, do a one-shot GET. Otherwise reuse the cached detail.
  const [fallbackDetail, setFallbackDetail] = useState(null);
  const [loadingFallback, setLoadingFallback] = useState(false);

  const handleEdit = useCallback((skill) => {
    if (!skill?.id) return;
    setEditingId(skill.id);
    setFallbackDetail(null);
  }, []);

  // Seed the edit form from whichever detail source is available. Priority:
  //   skillDetails[editingId] (cached from selection) → fallbackDetail (one-shot fetch)
  useEffect(() => {
    if (!editingId) {
      setEditForm({ name: '', description: '', prompt: '' });
      return;
    }
    const cached = skillDetails[editingId];
    if (cached && cached.id === editingId) {
      setEditForm({
        name:        cached.name || '',
        description: cached.desc || cached.description || '',
        prompt:      cached.prompt || '',
      });
      return;
    }
    // No cached detail → trigger one-shot fetch.
    if (!loadingFallback && (!fallbackDetail || fallbackDetail.id !== editingId)) {
      setLoadingFallback(true);
      api.get(`/skills/${encodeURIComponent(editingId)}`)
        .then((r) => {
          setFallbackDetail(r.data);
          setEditForm({
            name:        r.data.name || '',
            description: r.data.description || '',
            prompt:      r.data.prompt || '',
          });
        })
        .catch((e) => {
          alert('加载技能详情失败：' + explainError(e));
          setEditingId(null);
        })
        .finally(() => setLoadingFallback(false));
    }
  }, [editingId, skillDetails, fallbackDetail, loadingFallback]);

  const closeEditModal = useCallback(() => {
    if (savingEdit) return;
    setEditingId(null);
    setEditForm({ name: '', description: '', prompt: '' });
    setFallbackDetail(null);
  }, [savingEdit]);

  const saveEdit = useCallback(async () => {
    if (!editingId || savingEdit) return;
    if (!editForm.name.trim()) {
      alert('技能名称不能为空');
      return;
    }
    setSavingEdit(true);
    try {
      await api.put(`/skills/${encodeURIComponent(editingId)}`, {
        name:        editForm.name.trim(),
        description: editForm.description.trim(),
        prompt:      editForm.prompt,
      });
      refetch();
      setEditingId(null);
      setEditForm({ name: '', description: '', prompt: '' });
      setFallbackDetail(null);
    } catch (e) {
      alert('保存技能失败：' + explainError(e));
    } finally {
      setSavingEdit(false);
    }
  }, [editingId, editForm, refetch, savingEdit]);

  // ── Reference modal (2026-05-12) ────────────────────────────────────
  // 用户报告: skills 详情页的 References 列表无法查看 / 编辑.
  // 模态状态聚合在一个对象里, 避免 5 个 useState 各自变化导致的渲染抖动.
  // shape: { skillId, name, mode: 'view'|'edit', content, draft } | null
  const [refModal, setRefModal] = useState(null);
  const [refSaving, setRefSaving] = useState(false);
  const [refError, setRefError] = useState('');

  const handleOpenRef = useCallback((skill, ref, mode) => {
    if (!skill?.id || !ref?.name) return;
    const content = typeof ref.content === 'string' ? ref.content : '';
    setRefModal({
      skillId: skill.id,
      name:    ref.name,
      mode:    mode === 'edit' ? 'edit' : 'view',
      content,
      draft:   content,
    });
    setRefError('');
  }, []);

  const closeRefModal = useCallback(() => {
    if (refSaving) return;
    setRefModal(null);
    setRefError('');
  }, [refSaving]);

  const switchRefToEdit = useCallback(() => {
    setRefModal((m) => (m ? { ...m, mode: 'edit', draft: m.content } : m));
    setRefError('');
  }, []);

  const saveRef = useCallback(async () => {
    if (!refModal || refSaving) return;
    setRefSaving(true);
    setRefError('');
    try {
      // PUT /api/skills/{skill_id}/references/{filename}
      // 后端会校验 filename 白名单 (.md only, no path separators) 并拒绝创建新文件.
      const r = await api.put(
        `/skills/${encodeURIComponent(refModal.skillId)}/references/${encodeURIComponent(refModal.name)}`,
        { content: refModal.draft },
      );
      const newContent = typeof r.data?.content === 'string' ? r.data.content : refModal.draft;
      setRefModal((m) => (m ? { ...m, mode: 'view', content: newContent, draft: newContent } : m));
      // 后端写完成会失效缓存, 这里 refetch detail 让列表里的 size 也跟着更新.
      refetchDetail();
    } catch (e) {
      setRefError(explainError(e));
    } finally {
      setRefSaving(false);
    }
  }, [refModal, refSaving, refetchDetail]);

  // ── Delete skill modal (2026-05-12) ─────────────────────────────────
  // 不可逆操作, 走"输入 skill_id 确认"的强 UX (参照 GitHub 删仓库). 仅当用户在
  // 输入框里精确打出 skill_id 才允许提交. 错误不弹 alert, 走 inline 反馈.
  const [deleteTarget, setDeleteTarget] = useState(null); // skill object | null
  const [deleteConfirm, setDeleteConfirm] = useState('');
  const [deletingInFlight, setDeletingInFlight] = useState(false);
  const [deleteError, setDeleteError] = useState('');

  const handleDelete = useCallback((skill) => {
    if (!skill?.id) return;
    setDeleteTarget(skill);
    setDeleteConfirm('');
    setDeleteError('');
  }, []);

  const closeDeleteModal = useCallback(() => {
    if (deletingInFlight) return;
    setDeleteTarget(null);
    setDeleteConfirm('');
    setDeleteError('');
  }, [deletingInFlight]);

  const confirmDelete = useCallback(async () => {
    if (!deleteTarget || deletingInFlight) return;
    if (deleteConfirm !== deleteTarget.id) return; // 双重保险, 按钮已 disabled
    setDeletingInFlight(true);
    setDeleteError('');
    try {
      await api.delete(`/skills/${encodeURIComponent(deleteTarget.id)}`);
      const deletedId = deleteTarget.id;
      // 关模态 → refetch 列表 → 导航到默认 skill (列表里第一个).
      // 顺序很重要: 先清 state, refetch 才不会卡在已删 skill 的 detail 请求上.
      setDeleteTarget(null);
      setDeleteConfirm('');
      setSelectedId(null);
      refetch();
      // 如果当前路由就是被删的 skill, 把它从 URL 里抹掉 — useEffect 会自动接力
      // 到 skills[0]. replace:true 避免在历史栈里留下死链.
      if (skillId === deletedId) {
        navigate('/skills', { replace: true });
      }
    } catch (e) {
      setDeleteError(explainError(e));
    } finally {
      setDeletingInFlight(false);
    }
  }, [deleteTarget, deleteConfirm, deletingInFlight, refetch, navigate, skillId]);

  if (loading && !data) return <ApiLoadingShell title="技能管理" subtitle="正在加载技能定义" />;
  if (error   && !data) return <ApiErrorShell title="技能管理" error={error} onRetry={refetch} />;

  return (
    <>
      <ProtoSkillsPage
        navigate={navigate}
        skillId={selectedId}
        skills={skills}
        skillDetails={skillDetails}
        onSelectedChange={handleSelect}
        onTest={handleTest}
        onEdit={handleEdit}
        onOpenRef={handleOpenRef}
        onDelete={handleDelete}
      />

      {/* Edit modal — reuses .modal* CSS shared with chat session rename. */}
      {editingId && (
        <div className="modal-overlay" onClick={closeEditModal}>
          <div
            className="modal"
            onClick={(e) => e.stopPropagation()}
            style={{ width: 'min(720px, 90vw)' }}
          >
            <div className="modal-head">
              <div className="modal-title"><Icon name="edit" size={14} /> 编辑技能 · {editingId}</div>
              <button className="btn-icon-ghost" onClick={closeEditModal} disabled={savingEdit}>
                <Icon name="x" size={14} />
              </button>
            </div>
            <div className="modal-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              {loadingFallback && !editForm.name ? (
                <div style={{ padding: 24, textAlign: 'center', color: 'var(--text-tertiary)' }}>
                  加载技能详情…
                </div>
              ) : (
                <>
                  <div>
                    <label className="modal-label">名称</label>
                    <input
                      className="input"
                      value={editForm.name}
                      onChange={(e) => setEditForm((f) => ({ ...f, name: e.target.value }))}
                      disabled={savingEdit}
                    />
                  </div>
                  <div>
                    <label className="modal-label">描述</label>
                    <input
                      className="input"
                      value={editForm.description}
                      onChange={(e) => setEditForm((f) => ({ ...f, description: e.target.value }))}
                      disabled={savingEdit}
                    />
                  </div>
                  <div>
                    <label className="modal-label">SKILL.md prompt 内容</label>
                    <textarea
                      className="input"
                      value={editForm.prompt}
                      onChange={(e) => setEditForm((f) => ({ ...f, prompt: e.target.value }))}
                      disabled={savingEdit}
                      style={{ width: '100%', minHeight: 280, fontFamily: 'monospace', fontSize: 12, lineHeight: 1.5 }}
                    />
                    <div className="modal-hint" style={{ marginTop: 4 }}>
                      仅编辑 prompt body, 其它 frontmatter 字段 (model_hints / inline_references 等) 自动保留. references/ 文件请在详情页 References 列表中点击查看 / 编辑.
                    </div>
                  </div>
                </>
              )}
            </div>
            <div className="modal-foot">
              <button className="btn btn-ghost" onClick={closeEditModal} disabled={savingEdit}>取消</button>
              <button
                className="btn btn-primary"
                onClick={saveEdit}
                disabled={savingEdit || (loadingFallback && !editForm.name) || !editForm.name.trim()}
              >
                <Icon name="check" size={13} /> {savingEdit ? '保存中…' : '保存'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Reference 查看 / 编辑模态 (2026-05-12).
          复用 .modal* 样式; viewing 时 textarea 设 readOnly, editing 时可改并显示保存按钮.
          保存走 PUT /api/skills/{id}/references/{filename}, 后端只允许覆盖已存在文件. */}
      {refModal && (
        <div className="modal-overlay" onClick={closeRefModal}>
          <div
            className="modal"
            onClick={(e) => e.stopPropagation()}
            style={{ width: 'min(880px, 92vw)' }}
          >
            <div className="modal-head">
              <div className="modal-title">
                <Icon name={refModal.mode === 'edit' ? 'edit' : 'file-text'} size={14} />
                {refModal.mode === 'edit' ? '编辑参考文件' : '查看参考文件'} · {refModal.name}
              </div>
              <button className="btn-icon-ghost" onClick={closeRefModal} disabled={refSaving} title="关闭">
                <Icon name="x" size={14} />
              </button>
            </div>
            <div className="modal-body" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              <div className="ds-meta" style={{ color: 'var(--text-tertiary)' }}>
                {refModal.skillId} · {refModal.mode === 'edit' ? `${refModal.draft.length} 字符 (含换行)` : `${refModal.content.length} 字符`}
              </div>
              <textarea
                className="input"
                value={refModal.mode === 'edit' ? refModal.draft : refModal.content}
                readOnly={refModal.mode !== 'edit'}
                onChange={(e) => setRefModal((m) => (m ? { ...m, draft: e.target.value } : m))}
                disabled={refSaving}
                style={{
                  width: '100%',
                  minHeight: 360,
                  fontFamily: 'monospace',
                  fontSize: 12,
                  lineHeight: 1.55,
                  background: refModal.mode === 'edit' ? 'var(--bg-surface)' : 'var(--bg-raised)',
                }}
              />
              {refError && (
                <div className="modal-hint" style={{ color: 'var(--danger, #b42318)' }}>
                  保存失败：{refError}
                </div>
              )}
              <div className="modal-hint" style={{ marginTop: 0 }}>
                {refModal.mode === 'edit'
                  ? '保存后会立即生效, 下次 chat / 工具调用读到的是新内容. 仅允许覆盖已存在的 .md 文件.'
                  : '点击"编辑"可修改内容; 内容来自后端 GET /api/skills/{id} 的 references 字段.'}
              </div>
            </div>
            <div className="modal-foot">
              <button className="btn btn-ghost" onClick={closeRefModal} disabled={refSaving}>
                {refModal.mode === 'edit' ? '取消' : '关闭'}
              </button>
              {refModal.mode === 'view' ? (
                <button className="btn btn-primary" onClick={switchRefToEdit}>
                  <Icon name="edit" size={13} /> 编辑
                </button>
              ) : (
                <button
                  className="btn btn-primary"
                  onClick={saveRef}
                  disabled={refSaving || refModal.draft === refModal.content}
                  title={refModal.draft === refModal.content ? '内容未修改' : '保存到 references/'}
                >
                  <Icon name="check" size={13} /> {refSaving ? '保存中…' : '保存'}
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* 删除技能模态 (2026-05-12). 不可逆 → 用 type-to-confirm:
          用户必须精确输入 skill_id 才能点确认按钮. 比 window.confirm 多一步,
          换来对长 id (如 ai-knowledge-decomposition) 误删的强保护. */}
      {deleteTarget && (
        <div className="modal-overlay" onClick={closeDeleteModal}>
          <div
            className="modal"
            onClick={(e) => e.stopPropagation()}
            style={{ width: 'min(560px, 92vw)' }}
          >
            <div className="modal-head">
              <div className="modal-title">
                <Icon name="trash" size={14} /> 删除技能
              </div>
              <button className="btn-icon-ghost" onClick={closeDeleteModal} disabled={deletingInFlight} title="关闭">
                <Icon name="x" size={14} />
              </button>
            </div>
            <div className="modal-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div className="modal-warn">
                <Icon name="alert-triangle" size={16} />
                <div>
                  <div className="modal-warn-title">不可逆操作</div>
                  <div className="modal-warn-text">
                    将永久删除 <strong>{deleteTarget.name}</strong> 的整个目录, 包括 SKILL.md 和{' '}
                    <span className="mono">{deleteTarget.refs ?? 0}</span> 个参考文件. 后端不保留回收站, 仅 git 历史可恢复.
                  </div>
                </div>
              </div>
              <div>
                <label className="modal-label">
                  请输入技能 ID <span className="mono">{deleteTarget.id}</span> 以确认:
                </label>
                <input
                  className="input"
                  value={deleteConfirm}
                  onChange={(e) => setDeleteConfirm(e.target.value)}
                  disabled={deletingInFlight}
                  placeholder={deleteTarget.id}
                  autoFocus
                  style={{ fontFamily: 'monospace' }}
                />
              </div>
              {deleteError && (
                <div className="modal-hint" style={{ color: 'var(--state-danger)' }}>
                  删除失败：{deleteError}
                </div>
              )}
            </div>
            <div className="modal-foot">
              <button className="btn btn-ghost" onClick={closeDeleteModal} disabled={deletingInFlight}>取消</button>
              <button
                className="btn btn-danger"
                onClick={confirmDelete}
                disabled={deletingInFlight || deleteConfirm !== deleteTarget.id}
                title={deleteConfirm === deleteTarget.id ? '永久删除' : '请先输入完整 skill_id'}
              >
                <Icon name="trash" size={13} /> {deletingInFlight ? '删除中…' : '永久删除'}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

