// =========================================================================
// Shared store + nav + page shells
// (ESM port — proto components used directly from src/pages/*.jsx wrappers)
// =========================================================================
import React, { useState, useEffect, useRef, useMemo, useCallback, createContext, useContext } from 'react';
import Icon from '../components/Icon.jsx';

const DEFAULT_CHAT_MODEL = 'deepseek-v4-pro';

function preferredModel(models) {
  return models.find((m) => String(m?.modelId || m?.id || '').toLowerCase() === DEFAULT_CHAT_MODEL) || models[0];
}

// Hash router (kept for reference; no longer used — react-router-dom takes over)
const useHashRoute = () => {
  const [hash, setHash] = useState(() => window.location.hash || '#/');
  useEffect(() => {
    const onChange = () => setHash(window.location.hash || '#/');
    window.addEventListener('hashchange', onChange);
    return () => window.removeEventListener('hashchange', onChange);
  }, []);
  const navigate = useCallback((to) => {
    if (!to.startsWith('#')) to = '#' + to;
    window.location.hash = to;
  }, []);
  // Parse: '#/path/sub' -> ['path', 'sub']
  const parts = hash.replace(/^#\/?/, '').split('/').filter(Boolean);
  return { hash, parts, route: '/' + parts.join('/'), navigate };
};

// =========================================================================
// Side Rail — left vertical navigation, grouped (Linear / Notion style)
// =========================================================================
export const FloatingNav = ({ route, navigate, role = 'user', user = null }) => {
  const [menuOpen, setMenuOpen] = useState(false);
  const [notifOpen, setNotifOpen] = useState(false);
  const [copiedUsername, setCopiedUsername] = useState(false);
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem('rail_collapsed') === '1'; } catch { return false; }
  });
  const toggleCollapse = () => {
    setCollapsed(c => {
      const next = !c;
      try { localStorage.setItem('rail_collapsed', next ? '1' : '0'); } catch {}
      try { document.documentElement.style.setProperty('--rail-w', next ? '60px' : '92px'); } catch {}
      return next;
    });
  };
  React.useEffect(() => {
    document.documentElement.style.setProperty('--rail-w', collapsed ? '60px' : '92px');
  }, [collapsed]);
  const create = [
    { to: '/',        icon: 'sparkles',       label: 'Agent模式' },
    { to: '/chat',    icon: 'message-square', label: 'AI 对话' },
  ];
  const manage = [
    { to: '/history', icon: 'history',        label: '历史' },
    { to: '/kb',      icon: 'database',       label: '知识库' },
    { to: '/policy-graph', icon: 'graph',     label: '政策网格' },
    { to: '/skills',  icon: 'zap',            label: '技能' },
  ];
  const isAdmin = role === 'admin';
  const username = String(user?.username || '张明');
  const avatarText = username.trim().slice(0, 1).toUpperCase() || '张';
  const go = (to) => {
    setMenuOpen(false);
    navigate(to);
  };
  const copyUsername = async () => {
    try {
      await navigator.clipboard.writeText(username);
      setCopiedUsername(true);
      window.setTimeout(() => setCopiedUsername(false), 1400);
    } catch {
      window.prompt('复制用户名', username);
    }
  };
  const isActive = (to) => {
    if (to === '/') return route === '/';
    return route === to || route.startsWith(to + '/');
  };

  const RailBtn = ({ it, badge }) => (
    <button
      className={`rail-btn ${isActive(it.to) ? 'active' : ''}`}
      onClick={() => navigate(it.to)}
      title={collapsed ? it.label : undefined}
    >
      <span className="rail-btn-icon"><Icon name={it.icon} size={20} /></span>
      <span className="rail-btn-label">{it.label}</span>
      {isActive(it.to) && <span className="rail-active-bar" />}
      {badge && <span className="rail-badge">{badge}</span>}
    </button>
  );

  return (
    <aside className={`rail fade-in ${collapsed ? 'collapsed' : ''}`}>
      {/* Collapse toggle — sits at the very top right edge */}
      <button
        className="rail-collapse-btn"
        onClick={toggleCollapse}
        title={collapsed ? '展开导航' : '折叠导航'}
      >
        <Icon name={collapsed ? 'chevron-right' : 'chevron-left'} size={12} />
      </button>

      {/* Brand */}
      <button className="rail-brand" onClick={() => navigate('/')} title="新视界 Agent">
        <span className="rail-brand-mark"><Icon name="sparkles" size={18} /></span>
      </button>

      {/* Create group */}
      <div className="rail-group">
        <div className="rail-group-label">创造</div>
        {create.map(it => <RailBtn key={it.to} it={it} />)}
      </div>

      {/* Manage group */}
      <div className="rail-group">
        <div className="rail-group-label">管理</div>
        {manage.map(it => <RailBtn key={it.to} it={it} />)}
      </div>

      {/* Spacer pushes admin/user down */}
      <div className="rail-spacer" />

      {/* Notifications */}
      <div className="rail-notif-wrap">
        <button
          className={`rail-notif ${notifOpen ? 'open' : ''}`}
          onClick={() => setNotifOpen(o => !o)}
          title={collapsed ? '通知 · 3 条未读' : undefined}
        >
          <span className="rail-notif-icon">
            <Icon name="bell" size={collapsed ? 18 : 14} />
          </span>
          {!collapsed && (
            <span className="rail-notif-meta">
              <span className="rail-notif-num">3</span>
              <span className="rail-notif-label">条未读</span>
            </span>
          )}
        </button>
        {notifOpen && (
          <>
            <div style={{ position: 'fixed', inset: 0, zIndex: 100 }} onClick={() => setNotifOpen(false)} />
            <div className="notif-popover" style={{ zIndex: 200 }}>
              <div className="notif-head">
                <div className="notif-head-title">
                  <Icon name="bell" size={13} />
                  <span>通知中心</span>
                  <span className="notif-count">3</span>
                </div>
                <button className="btn-link-mini">全部已读</button>
              </div>
              <div className="notif-list scroll">
                <div className="notif-item unread">
                  <div className="notif-icon success"><Icon name="check" size={12} /></div>
                  <div className="notif-body">
                    <div className="notif-title">方案已生成完成</div>
                    <div className="notif-text">「智能制造质检系统方案设计」已完成 4 阶段产物，共 28 页</div>
                    <div className="notif-meta">2 分钟前 · <button className="btn-link-mini" onClick={() => { setNotifOpen(false); navigate('/result/job-1'); }}>查看</button></div>
                  </div>
                </div>
                <div className="notif-item unread">
                  <div className="notif-icon warn"><Icon name="alert-triangle" size={12} /></div>
                  <div className="notif-body">
                    <div className="notif-title">数据源 hunan.gov.cn 探测失败</div>
                    <div className="notif-text">3 次重试后仍超时（30s），已自动切换备用源</div>
                    <div className="notif-meta">14 分钟前 · <button className="btn-link-mini" onClick={() => { setNotifOpen(false); navigate('/admin/sources'); }}>查看探测</button></div>
                  </div>
                </div>
                <div className="notif-item unread">
                  <div className="notif-icon info"><Icon name="database" size={12} /></div>
                  <div className="notif-body">
                    <div className="notif-title">知识库「政策归档」分块完成</div>
                    <div className="notif-text">12,406 条文档已嵌入向量索引（耗时 6m 12s）</div>
                    <div className="notif-meta">1 小时前 · <button className="btn-link-mini" onClick={() => { setNotifOpen(false); navigate('/kb'); }}>打开</button></div>
                  </div>
                </div>
                <div className="notif-item">
                  <div className="notif-icon"><Icon name="message-square" size={12} /></div>
                  <div className="notif-body">
                    <div className="notif-title">分享链接被打开</div>
                    <div className="notif-text">「客户分群增长策略分析」被外部访客查看 2 次</div>
                    <div className="notif-meta">昨天 16:42</div>
                  </div>
                </div>
                <div className="notif-item">
                  <div className="notif-icon"><Icon name="zap" size={12} /></div>
                  <div className="notif-body">
                    <div className="notif-title">技能更新可用</div>
                    <div className="notif-text">「行业研究员」v2.4 — 新增产业链上下游推理</div>
                    <div className="notif-meta">2 天前</div>
                  </div>
                </div>
              </div>
              <div className="notif-foot">
                <button className="btn-link-mini">通知设置</button>
                <button className="btn-link-mini">查看全部</button>
              </div>
            </div>
          </>
        )}
      </div>

      {/* Admin */}
      {isAdmin && (
        <div className="rail-group rail-group-admin">
          <div className="rail-group-label">运维</div>
          <RailBtn it={{ to: '/admin', icon: 'shield-check', label: '后台' }} badge="A" />
        </div>
      )}

      {/* Avatar */}
      <div className="rail-user-wrap">
        <button className="rail-user" onClick={() => setMenuOpen(o => !o)}>
          <span className="rail-user-avatar">{avatarText}</span>
          <span className="rail-user-name">{username}</span>
          <span className="rail-user-caret"><Icon name="chevron-up" size={12} /></span>
        </button>
        {menuOpen && (
          <>
            <div style={{ position: 'fixed', inset: 0, zIndex: 100 }} onClick={() => setMenuOpen(false)} />
            <div className="user-menu rail-user-menu" style={{ zIndex: 200 }}>
              <div className="user-menu-header">
                <div className="user-menu-name">{username}</div>
                <div className="user-menu-role">{isAdmin ? '管理员 · 运维' : '高级研究员'} · 内部AI</div>
              </div>
              <button className="user-menu-item" onClick={() => go('/me')}>
                <Icon name="user" /> 个人中心
              </button>
              <button className="user-menu-item" onClick={copyUsername}>
                <Icon name={copiedUsername ? 'check' : 'copy'} /> {copiedUsername ? '已复制用户名' : '复制用户名'}
              </button>
              {isAdmin && (
                <>
                  <div className="user-menu-section-label">管理员后台</div>
                  <button className="user-menu-item admin-entry" onClick={() => go('/admin')}>
                    <Icon name="shield-check" /> 进入后台
                  </button>
                </>
              )}
              <div style={{ height: 1, background: 'var(--border-subtle)', margin: '4px 0' }} />
              <button className="user-menu-item danger" onClick={() => { setMenuOpen(false); navigate('/login'); }}>
                <Icon name="log-out" /> 退出登录
              </button>
            </div>
          </>
        )}
      </div>
    </aside>
  );
};

// =========================================================================
// Login Page
// =========================================================================
export const LoginPage = ({ navigate }) => {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPwd, setShowPwd] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const submit = (e) => {
    e?.preventDefault();
    if (!username || !password) {
      setError('请输入账号和密码');
      return;
    }
    setError('');
    setLoading(true);
    setTimeout(() => {
      setLoading(false);
      navigate('/');
    }, 800);
  };

  return (
    <div className="login-page fade-in">
      <div className="login-bg-grid" />
      <div className="login-card">
        <div className="login-brand">
          <div className="login-logo">
            <Icon name="sparkles" size={26} />
          </div>
          <div>
            <div className="login-title">新视界 Agent</div>
            <div className="login-tagline">深度分析 · 方案生成 · 知识沉淀</div>
          </div>
        </div>

        <div className="login-divider"><span>账户登录</span></div>

        <form onSubmit={submit} className="login-form">
          <div className="login-field">
            <label className="login-label">账号</label>
            <div className="login-input-wrap">
              <Icon name="user" size={15} className="login-input-icon" />
              <input
                className="input login-input"
                type="text"
                placeholder="请输入用户名或工号"
                value={username}
                onChange={e => setUsername(e.target.value)}
                autoFocus
              />
            </div>
          </div>
          <div className="login-field">
            <label className="login-label">密码</label>
            <div className="login-input-wrap">
              <Icon name="lock" size={15} className="login-input-icon" />
              <input
                className="input login-input"
                type={showPwd ? 'text' : 'password'}
                placeholder="请输入密码"
                value={password}
                onChange={e => setPassword(e.target.value)}
              />
              <button type="button" className="login-input-toggle" onClick={() => setShowPwd(s => !s)}>
                <Icon name={showPwd ? 'eye-off' : 'eye'} size={15} />
              </button>
            </div>
          </div>
          {error && <div className="login-error"><Icon name="alert-circle" size={13} />{error}</div>}
          <button type="submit" className="btn btn-primary btn-lg" style={{ width: '100%' }} disabled={loading}>
            {loading ? <><Icon name="loader" size={14} style={{ animation: 'spin 1s linear infinite' }} />验证中…</> : <>登 录 <Icon name="arrow-right" size={14} /></>}
          </button>
        </form>

        <div className="login-foot">
          <span>遇到问题请联系</span>
          <a href="#">IT 支持</a>
          <span>·</span>
          <span>v2.4.1</span>
        </div>
      </div>
    </div>
  );
};

// =========================================================================
// Home / 方案生成
// =========================================================================
// commit 4 wiring: when `onGenerate` is supplied, the wrapper handles the
// POST /api/jobs round-trip. Without it (standalone proto preview) we
// fall back to the original mock navigate so the page is still demoable.
export const HomePage = ({ navigate, onGenerate, submitting, submitError = '', models: modelsProp, modelsLoading = false, modelsError = null }) => {
  const [text, setText] = useState('');
  const [template, setTemplate] = useState('concept');
  const [model, setModel] = useState('');
  const [sourceIdx, setSourceIdx] = useState(0);
  const [webEnabled, setWebEnabled] = useState(true);
  const [parallel, setParallel] = useState(true);
  const [files, setFiles] = useState([]);
  const [contractMeta, setContractMeta] = useState({ partyRole: '甲方', contractType: '', subjectMatter: '', coreDemand: '' });
  const [dragOver, setDragOver] = useState(false);
  const [showModelMenu, setShowModelMenu] = useState(false);
  const fileInputRef = useRef(null);

  const examples = [
    'AI 智能客服系统',
    '智慧城市数据中台',
    '企业知识管理平台',
    '工业 IoT 监控方案',
    '内部研发协作流程',
    '客户增长分析体系',
  ];
  const templates = [
    { id: 'map',     name: '知识地图', sub: '可视化知识关系网络',  icon: 'graph' },
    { id: 'concept', name: '概念方案', sub: '战略层面方案设计',     icon: 'compass' },
    { id: 'impl',    name: '实施方案', sub: '可落地执行计划',        icon: 'layers' },
    { id: 'enterprise', name: '企业调查', sub: '工商 · 股权 · 风险', icon: 'briefcase', special: true },
    { id: 'contract', name: '合同审查', sub: '上传合同 · 风险扫描', icon: 'gavel' },
  ];
  const models = modelsProp ?? [
    { id: 'Pro/zai-org/GLM-5.1', modelId: 'Pro/zai-org/GLM-5.1', name: 'Pro/zai-org/GLM-5.1', sub: 'SiliconFlow', group: 'SiliconFlow', sourceIdx: 0 },
    { id: 'deepseek-ai/DeepSeek-V4-Flash', modelId: 'deepseek-ai/DeepSeek-V4-Flash', name: 'deepseek-ai/DeepSeek-V4-Flash', sub: 'SiliconFlow', group: 'SiliconFlow', sourceIdx: 0 },
    { id: 'Pro/moonshotai/Kimi-K2.6', modelId: 'Pro/moonshotai/Kimi-K2.6', name: 'Pro/moonshotai/Kimi-K2.6', sub: 'SiliconFlow', group: 'SiliconFlow', sourceIdx: 0 },
  ];
  const modelsReady = models.length > 0 && !modelsLoading && !modelsError;
  const effectiveWebEnabled = template === 'enterprise' || webEnabled;
  const canSubmit = template === 'contract' ? files.length > 0 : text.trim();
  useEffect(() => {
    if (models.length > 0 && !models.some((m) => m.id === model)) {
      const preferred = preferredModel(models);
      setModel(preferred.id);
      setSourceIdx(preferred.sourceIdx || 0);
    }
  }, [models, model]);

  const addFiles = (fileList) => {
    const next = Array.from(fileList || []);
    if (next.length) setFiles((prev) => [...prev, ...next]);
  };

  const generate = () => {
    if (!canSubmit) return;
    if (!modelsReady) return;
    const selectedModel = models.find((m) => m.id === model && (m.sourceIdx || 0) === sourceIdx) || models[0] || null;
    if (onGenerate) {
      // Delegate to the wrapper — it handles POST /api/jobs + navigation.
      onGenerate({
        input: text,
        template,
        model: selectedModel?.modelId || selectedModel?.id || '',
        modelId: selectedModel?.modelId || selectedModel?.id || '',
        sourceIdx: selectedModel?.sourceIdx || 0,
        enableTools: effectiveWebEnabled,
        orchestrator: parallel,
        files,
        contractMeta,
      });
      return;
    }
    // Fallback for standalone proto preview (no real backend).
    const prefix = template === 'enterprise' ? 'ent-' : 'job-';
    navigate('/result/' + prefix + Date.now());
  };

  return (
    <div className="page home-page">
      <div className="home-shell fade-in">
        <div className="home-hero">
          <div className="home-hero-eyebrow">
            <span className="dot accent" />
            <span className="label">Agent模式 · AGENT MODE</span>
          </div>
          <h1 className="home-title">
            <span className="brand-gradient">
              <span className="brand-cn">新视界</span><span className="brand-en">Agent</span>
            </span>
          </h1>
          <p className="home-subtitle">
            输入你的需求，由 Agent 协同拆解核心痛点 — 从知识地图到落地方案，一次生成。
          </p>
        </div>

        <div
          className={`home-workspace card ${dragOver ? 'drag-over' : ''}`}
          onDragOver={(e) => {
            e.preventDefault();
            if (!submitting) setDragOver(true);
          }}
          onDragLeave={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget)) setDragOver(false);
          }}
          onDrop={(e) => {
            e.preventDefault();
            setDragOver(false);
            if (submitting) return;
            addFiles(e.dataTransfer?.files);
          }}
        >
          <div className="home-drop-hint">
            <Icon name="paperclip" size={16} />
            拖拽文件到这里，自动加入附件
          </div>
          <textarea
            className="textarea home-input"
            placeholder={template === 'contract' ? '补充你的审查重点 — 例如「重点关注付款、验收、违约责任和单方解约权」…' : '描述你想要分析或设计的方案 — 例如「设计一个面向制造业的 AI 质检系统，包含数据采集、模型训练、缺陷识别和报表分析」…'}
            value={text}
            onChange={e => setText(e.target.value)}
          />

          {template === 'contract' && (
            <div className="contract-fields">
              <label className="contract-field">
                <span>我方身份</span>
                <select value={contractMeta.partyRole} onChange={(e) => setContractMeta((m) => ({ ...m, partyRole: e.target.value }))}>
                  <option value="甲方">甲方</option>
                  <option value="乙方">乙方</option>
                </select>
              </label>
              <label className="contract-field">
                <span>合同类型</span>
                <input value={contractMeta.contractType} onChange={(e) => setContractMeta((m) => ({ ...m, contractType: e.target.value }))} placeholder="例如：采购合同" />
              </label>
              <label className="contract-field">
                <span>合同标的物</span>
                <input value={contractMeta.subjectMatter} onChange={(e) => setContractMeta((m) => ({ ...m, subjectMatter: e.target.value }))} placeholder="例如：智能硬件设备" />
              </label>
              <label className="contract-field wide">
                <span>我方核心诉求</span>
                <input value={contractMeta.coreDemand} onChange={(e) => setContractMeta((m) => ({ ...m, coreDemand: e.target.value }))} placeholder="例如：控制验收和付款风险" />
              </label>
            </div>
          )}

          {submitError && (
            <div className="login-error" style={{ marginTop: 12 }}>
              <Icon name="alert-circle" size={13} /> 生成任务创建失败：{submitError}
            </div>
          )}
          {modelsError && (
            <div className="login-error" style={{ marginTop: 12 }}>
              <Icon name="alert-circle" size={13} /> 模型列表加载失败，请刷新页面或重新登录后重试。
            </div>
          )}

          {files.length > 0 && (
            <div className="home-files">
              {files.map((f, i) => (
                <div key={`${f.name}-${i}`} className="file-chip text">
                  <Icon name="file-text" size={12} />
                  <span className="file-chip-name">{f.name}</span>
                  <span className="file-chip-meta">{Math.ceil((f.size || 0) / 1024)} KB</span>
                  <button className="file-chip-x" onClick={() => setFiles(files.filter((_, j) => j !== i))}>
                    <Icon name="x" size={11} />
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="home-toolbar">
            <div className="home-templates">
              {templates.map(t => (
                <button
                  key={t.id}
                  className={`template-btn ${template === t.id ? 'active' : ''} ${t.special ? 'special' : ''}`}
                  onClick={() => {
                    setTemplate(t.id);
                    // enterprise 默认开启联网 + 蜂群 — 跟我们推荐的"orchestrator-worker
                    // 6 维并行" 配置一致. 用户报告 job-153/154 跑得慢的根因就是
                    // 选了 enterprise 但没主动点亮蜂群开关. 默认 ON 后用户仍可手动关.
                    if (t.id === 'enterprise') {
                      setWebEnabled(true);
                      setParallel(true);
                    } else if (t.id === 'contract') {
                      setWebEnabled(false);
                      setParallel(false);
                    }
                  }}
                >
                  <Icon name={t.icon} size={16} />
                  <div className="template-btn-text">
                    <div className="template-btn-name">{t.name}</div>
                    <div className="template-btn-sub">{t.sub}</div>
                  </div>
                  {template === t.id && <Icon name="check" size={14} className="template-btn-check" />}
                </button>
              ))}
            </div>
          </div>

          <div className="home-bottom-bar">
            <div className="home-bottom-left">
              <input
                ref={fileInputRef}
                type="file"
                multiple
                style={{ display: 'none' }}
                accept={template === 'contract' ? '.pdf,.docx,.txt,.md,.csv,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain,text/markdown,text/csv' : '.txt,.md,.csv,.json,.xml,.yaml,.yml,.log,text/plain,text/markdown,text/csv,application/json'}
                onChange={(e) => {
                  addFiles(e.target.files);
                  e.target.value = '';
                }}
              />
              <button className="composer-tool" onClick={() => fileInputRef.current?.click()} disabled={submitting}>
                <Icon name="paperclip" size={14} /> 添加文件
              </button>
              <button
                className={`composer-tool ${effectiveWebEnabled ? 'active' : ''}`}
                onClick={() => {
                  if (template === 'enterprise') {
                    setWebEnabled(true);
                    return;
                  }
                  setWebEnabled(w => {
                    const next = !w;
                    if (!next) setParallel(false);
                    return next;
                  });
                }}
              >
                <Icon name="globe" size={14} /> 联网工具{template === 'enterprise' ? ' · 必需' : ''}
              </button>
              <div className="composer-divider" />
              <div style={{ position: 'relative' }}>
                <button className="composer-tool" onClick={() => setShowModelMenu((v) => !v)} disabled={submitting}>
                  <Icon name="cpu" size={14} /> {modelsError ? '模型列表加载失败' : model || (modelsLoading ? '模型加载中' : models.length ? '选择模型' : '暂无可用模型')}
                  <Icon name="chevron-down" size={11} />
                </button>
                {showModelMenu && (
                  <>
                    <div style={{ position: 'fixed', inset: 0, zIndex: 50 }} onClick={() => setShowModelMenu(false)} />
                    <div className="composer-menu">
                      {models.map((m, index) => {
                        const showGroup = m.group && models[index - 1]?.group !== m.group;
                        return (
                        <React.Fragment key={m.id}>
                          {showGroup && <div className="composer-menu-group">{m.group}</div>}
                          <button
                            className={`composer-menu-item single ${m.id === model && (m.sourceIdx || 0) === sourceIdx ? 'checked' : ''}`}
                            onClick={() => {
                              setModel(m.id);
                              setSourceIdx(m.sourceIdx || 0);
                              setShowModelMenu(false);
                            }}
                          >
                            <div className="composer-menu-icon"><Icon name="cpu" size={14} /></div>
                            <div className="composer-menu-text">
                              <div className="composer-menu-name">{m.name || m.id}</div>
                              <div className="composer-menu-sub">{m.sub || `source #${m.sourceIdx || 0}`}</div>
                            </div>
                            {m.id === model && (m.sourceIdx || 0) === sourceIdx && <Icon name="check" size={13} className="composer-menu-check" />}
                          </button>
                        </React.Fragment>
                      );})}
                    </div>
                  </>
                )}
              </div>
            </div>
            <button className="btn btn-primary btn-lg" onClick={generate} disabled={!canSubmit || submitting || !modelsReady}>
              <Icon name={submitting ? 'loader' : 'sparkles'} size={15} style={submitting ? { animation: 'spin 1s linear infinite' } : undefined} /> {submitting ? '提交中…' : '启动 Agent'}
            </button>
          </div>

          {template === 'enterprise' && (
            <div className="home-parallel">
              <div className="home-parallel-icon"><Icon name="zap" size={14} /></div>
              <div className="home-parallel-body">
                <div className="home-parallel-title">
                  六维 Agent 蜂群 <span className="beta-tag">BETA</span>
                  <span
                    className={`home-parallel-state ${parallel ? 'on' : 'off'}`}
                    style={{
                      marginLeft: 8,
                      padding: '2px 8px',
                      borderRadius: 999,
                      fontSize: 11,
                      fontWeight: 600,
                      background: parallel ? 'rgba(16,185,129,0.14)' : 'rgba(148,163,184,0.18)',
                      color: parallel ? '#059669' : '#64748b',
                    }}
                  >
                    {parallel ? '已开启' : '已关闭'}
                  </span>
                </div>
                <div className="home-parallel-sub">
                  6 个专业 Agent 并行协作 — 联网检索 / 知识库 / 企业数据 / 行业研究 / 竞品分析 / 风险扫描，速度提升 3-5×
                </div>
              </div>
              <div
                className={`switch ${parallel ? 'on' : ''}`}
                onClick={() => {
                  if (!effectiveWebEnabled) setWebEnabled(true);
                  setParallel(p => !p);
                }}
              />
            </div>
          )}
        </div>

        <div className="home-examples">
          <div className="home-examples-label"><Icon name="spark" size={13} /> 试试这些例子</div>
          <div className="home-examples-list">
            {examples.map((e, i) => (
              <button key={i} className="example-chip" onClick={() => setText(e + ' — 请深入分析市场现状、技术路径与落地难点。')}>
                {e}
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
};
