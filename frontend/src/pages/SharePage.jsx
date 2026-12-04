// src/pages/SharePage.jsx — commit 6 wiring (public, no auth)
//
// GET /api/share/{token} returns { html, input, type, time, status, progress, streamText, thinkText, errorMsg }.
// We mount this route OUTSIDE ProtectedRoute (see App.jsx) so unauthenticated
// users can still view shared analyses — that's the whole point of the
// share token. The token itself is the capability (~96 bits unguessable).

import { useEffect } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import api from '../api/client.js';
import { useApi, ApiLoadingShell, ApiErrorShell } from '../hooks/useApi.jsx';
import Icon from '../components/Icon.jsx';
import {
  RuntimeDetails,
  RuntimeSection,
  RuntimeShell,
  RuntimeStaticPanel,
  RuntimeStream,
} from '../components/RuntimePanel.jsx';
import { normalizeRuntimeStatus, toRuntimeStats } from '../utils/runtimeAdapters.js';
import { sanitizeResultHtmlForFrame } from '../utils/resultAdapters.js';

const TPL_LABEL = {
  panorama:   '知识地图',
  report:     '概念方案',
  apidoc:     '实施方案',
  disclosure: '披露文档',
  enterprise: '企业调查',
};

export default function SharePage() {
  const navigate = useNavigate();
  const { token } = useParams();

  const { data, loading, error, refetch } = useApi(
    () => !token
      ? Promise.reject(new Error('缺少分享 token'))
      : api.get(`/share/${token}`).then((r) => r.data),
    [token]
  );

  const rawStatus = data?.status || (data?.html ? 'done' : 'running');
  const status = normalizeRuntimeStatus(rawStatus);
  const isRunning = status === 'queued' || status === 'running';

  useEffect(() => {
    if (!isRunning) return undefined;
    const timer = window.setInterval(() => refetch(), 5000);
    return () => window.clearInterval(timer);
  }, [isRunning, refetch]);

  if (loading && !data) return <ApiLoadingShell title="分享内容" subtitle="加载分享文档…" />;
  if (error || !data)   return <ApiErrorShell title="分享" error={error || new Error('链接无效或已过期')} onRetry={refetch} />;

  const tplLabel = TPL_LABEL[data.type] || data.type || '方案';
  const progressPct = status === 'queued' ? 8 : status === 'running' ? 55 : 100;
  const runtimeSummary = toRuntimeStats({
    streamText: data.streamText || '',
    thinkText: data.thinkText || '',
  });
  const displayedHtml = sanitizeResultHtmlForFrame(data.html || '');

  return (
    <div className="share-page">
      <div className="share-topbar">
        <div className="share-topbar-left">
          <div className="share-brand">
            <div className="share-logo"><Icon name="sparkles" size={13} /></div>
            <span>新视界 Agent</span>
          </div>
          <span className="chip accent"><Icon name="layers" size={11} /> {tplLabel}</span>
          {isRunning && <span className="chip"><Icon name="loader" size={11} /> 生成中</span>}
          {status === 'failed' && <span className="chip danger"><Icon name="alert-circle" size={11} /> 失败</span>}
          <span className="share-input-summary">{(data.input || '').slice(0, 80)}</span>
        </div>
        <div className="row" style={{ gap: 8 }}>
          <span className="chip"><Icon name="clock" size={11} /> {(data.time || '').slice(0, 16)}</span>
          {displayedHtml && (
            <a className="btn btn-sm" href={`/api/share/${token}/pdf`}>
              <Icon name="download" size={12} /> 下载 PDF
            </a>
          )}
          <button className="btn btn-primary btn-sm" onClick={() => navigate('/login')}>
            登录 / 注册 <Icon name="arrow-right" size={12} />
          </button>
        </div>
      </div>
      <div className="share-body">
        {displayedHtml ? (
          <div className="share-content share-content--fullscreen">
            <iframe
              title="shared-result"
              srcDoc={displayedHtml}
              sandbox="allow-scripts allow-popups"
              referrerPolicy="no-referrer"
            />
          </div>
        ) : status === 'failed' ? (
          <RuntimeStaticPanel
            icon="alert-circle"
            title="公开任务生成失败"
            meta={data.errorMsg || '未知错误'}
          >
            <RuntimeStream muted>{data.streamText || '没有可展示的流式输出。'}</RuntimeStream>
            {data.thinkText && <RuntimeStream muted>{data.thinkText}</RuntimeStream>}
          </RuntimeStaticPanel>
        ) : (
          <RuntimeShell
            status={status}
            title={isRunning ? '公开任务正在生成' : '公开任务暂无 HTML 结果'}
            subtitle={data.progress || (isRunning ? '结果会自动刷新，请稍候…' : '当前仅有运行过程或原始文本')}
            stats={runtimeSummary}
            progress={progressPct}
          >
            <RuntimeSection
              icon="terminal"
              title="实时输出"
              meta={data.streamText ? `${data.streamText.length} 字` : '等待首个 token'}
              primary
            >
              <RuntimeStream>
                {data.streamText || '等待模型输出…'}
                {isRunning && <span className="cursor-blink">▍</span>}
              </RuntimeStream>
            </RuntimeSection>
            {data.thinkText && (
              <RuntimeDetails
                icon="brain"
                title="模型思考"
                meta={`${data.thinkText.length} 字`}
              >
                <RuntimeStream muted>{data.thinkText}</RuntimeStream>
              </RuntimeDetails>
            )}
          </RuntimeShell>
        )}
      </div>
    </div>
  );
}
