// src/pages/KbPage.jsx — commit 2 wiring (GET /api/kb/list)
// commit 5e wiring: create + delete callbacks
// commit 5g wiring: upload via POST /api/kb/upload
// commit 5h Phase 1 wiring: 编辑 / 真文档列表 / 单文档删除
//
// Schema mapping (backend → proto):
//   id          → 'kb' + id  (proto stores slug-style ids; cast to string)
//   description → desc
//   doc_count   → docs
//   created_at  → time (YYYY-MM-DD slice)
//   chunks      → not in /list response; show 0 here, real number lives on detail page
//
// Selection model (5h): the wrapper now OWNS the active-KB selection state
// because we need to fire a useApi for GET /api/kb/:id/documents whenever
// the user picks a different KB. Pre-5h proto held its own `selected` state
// in useState; we kept that as fallback for standalone demo mode but now
// pass `selectedId` + `onSelectedChange` down so the proto becomes a
// controlled component when wrapped.
//
// Callback layer:
//   handleCreate(form)        POST /api/kb {name, description}; throw on error
//   handleDelete(id)          DELETE /api/kb/<rawId>; refetch on success.
//   handleUpload(id, files)   POST /api/kb/upload?kb_id=<rawId> multipart.
//   handleEdit(id, {name,desc})  PUT /api/kb/<rawId> {name, description}.
//   handleDeleteDoc(id, filename)  DELETE /api/kb/<rawId>/documents?filename=
//                             — Refetches BOTH the kb list (so doc_count drops
//                               in the sidebar) AND the documents list (so
//                               the row disappears from the right pane).

import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../api/client.js';
import { useApi, ApiLoadingShell, ApiErrorShell } from '../hooks/useApi.jsx';
import { KbPage as ProtoKbPage } from '../_proto_jsx/app-pages.jsx';
import { adaptKbListItem } from '../utils/kbAdapters.js';

/** Strip 'kb' prefix off proto id to recover the numeric backend id. */
function rawKbId(stringId) {
  return String(stringId).replace(/^kb/, '');
}

function explainError(e) {
  return e?.response?.data?.detail || e?.message || '未知错误';
}

const KB_UPLOAD_MAX_BYTES = 50 * 1024 * 1024;

export default function KbPage() {
  const navigate = useNavigate();
  const { data, loading, error, refetch } = useApi(
    () => api.get('/kb/list').then((r) => r.data),
    []
  );
  const { data: embeddingConfig } = useApi(
    () => api.get('/kb/embedding-config').then((r) => r.data).catch(() => null),
    []
  );

  const kbs = useMemo(() => (data || []).map(adaptKbListItem), [data]);

  // commit 5h: lifted active-KB selection. Default to the first KB once
  // the list loads. We compare by string id ('kb<n>'); if the user's
  // saved selection no longer matches any current row (e.g. they just
  // deleted that KB), reset to the new first row.
  const [selectedId, setSelectedId] = useState(null);
  useEffect(() => {
    if (kbs.length === 0) {
      if (selectedId !== null) setSelectedId(null);
      return;
    }
    if (!kbs.find((k) => k.id === selectedId)) {
      setSelectedId(kbs[0].id);
    }
  }, [kbs, selectedId]);

  // commit 5h: fetch per-KB document list when selection changes. Returns
  // [{filename, chunks, size_bytes, created_at}, ...]. Errors surface as
  // null (proto shows empty state); we don't crash the whole page on one
  // failed sub-fetch.
  const numericKbId = selectedId ? rawKbId(selectedId) : null;
  const { data: docsData, refetch: refetchDocs } = useApi(
    () => numericKbId == null
      ? Promise.resolve({ documents: [] })
      : api.get(`/kb/${numericKbId}/documents`).then((r) => r.data).catch(() => ({ documents: [] })),
    [numericKbId]
  );
  const documents = docsData?.documents || [];

  const handleCreate = useCallback(async (form) => {
    try {
      await api.post('/kb', {
        name:        form.name.trim(),
        description: (form.desc || '').trim(),
      });
      refetch();
    } catch (e) {
      alert('创建知识库失败：' + explainError(e));
      throw e;
    }
  }, [refetch]);

  const handleDelete = useCallback(async (kbStringId) => {
    try {
      await api.delete(`/kb/${rawKbId(kbStringId)}`);
      refetch();
    } catch (e) {
      alert('删除知识库失败：' + explainError(e));
    }
  }, [refetch]);

  const handleUpload = useCallback(async (kbStringId, files) => {
    const list = Array.from(files || []);
    if (!list.length) return;
    const oversized = list.find((file) => file.size > KB_UPLOAD_MAX_BYTES);
    if (oversized) {
      alert(`上传文档失败：${oversized.name || '文件'} 超过 50MB 上限`);
      return;
    }
    try {
      for (const file of list) {
        const form = new FormData();
        form.append('file', file);
        await api.post(`/kb/upload?kb_id=${encodeURIComponent(rawKbId(kbStringId))}`, form, {
          headers: { 'Content-Type': 'multipart/form-data' },
          timeout: 600000,
        });
      }
      refetch();      // sidebar's doc_count
      refetchDocs();  // detail pane's document list
    } catch (e) {
      alert('上传文档失败：' + explainError(e));
    }
  }, [refetch, refetchDocs]);

  // commit 5h Phase 1: PUT /api/kb/:id — name/description edit.
  // Re-throw on error so proto's catch keeps the inline edit form open.
  const handleEdit = useCallback(async (kbStringId, formObj) => {
    try {
      await api.put(`/kb/${rawKbId(kbStringId)}`, {
        name:        (formObj.name || '').trim(),
        description: (formObj.desc || '').trim(),
      });
      refetch();
    } catch (e) {
      alert('编辑知识库失败：' + explainError(e));
      throw e;
    }
  }, [refetch]);

  // commit 5h Phase 1: DELETE /api/kb/:id/documents?filename=
  // Backend recomputes doc_count authoritatively so kbs[].docs gets the
  // right new value after refetch. We refetch BOTH list (sidebar doc count)
  // and documents (right pane row).
  const handleDeleteDoc = useCallback(async (kbStringId, filename) => {
    try {
      await api.delete(`/kb/${rawKbId(kbStringId)}/documents`, {
        params: { filename },
      });
      refetch();
      refetchDocs();
    } catch (e) {
      alert('删除文档失败：' + explainError(e));
      throw e;
    }
  }, [refetch, refetchDocs]);

  const handleViewDoc = useCallback(async (kbStringId, filename) => {
    try {
      const { data: detail } = await api.get(`/kb/${rawKbId(kbStringId)}/documents/detail`, {
        params: { filename },
      });
      return detail;
    } catch (e) {
      alert('读取文档失败：' + explainError(e));
      throw e;
    }
  }, []);

  const handleRenameDoc = useCallback(async (kbStringId, filename, newFilename) => {
    try {
      const { data: detail } = await api.put(`/kb/${rawKbId(kbStringId)}/documents/rename`, {
        filename,
        new_filename: newFilename,
      });
      refetchDocs();
      return detail;
    } catch (e) {
      alert('重命名文档失败：' + explainError(e));
      throw e;
    }
  }, [refetchDocs]);

  const handleUpdateChunk = useCallback(async (kbStringId, chunkId, content) => {
    try {
      const { data: detail } = await api.put(`/kb/${rawKbId(kbStringId)}/chunks/${chunkId}`, {
        content,
      });
      refetchDocs();
      return detail;
    } catch (e) {
      alert('保存分块失败：' + explainError(e));
      throw e;
    }
  }, [refetchDocs]);

  if (loading && !data) return <ApiLoadingShell title="知识库管理" subtitle="正在加载知识库列表" />;
  if (error   && !data) return <ApiErrorShell title="知识库管理" error={error} onRetry={refetch} />;

  return (
    <ProtoKbPage
      navigate={navigate}
      kbs={kbs}
      embeddingConfig={embeddingConfig}
      selectedId={selectedId}
      onSelectedChange={setSelectedId}
      documents={documents}
      onCreate={handleCreate}
      onDelete={handleDelete}
      onUpload={handleUpload}
      onEdit={handleEdit}
      onDeleteDoc={handleDeleteDoc}
      onViewDoc={handleViewDoc}
      onRenameDoc={handleRenameDoc}
      onUpdateChunk={handleUpdateChunk}
    />
  );
}
