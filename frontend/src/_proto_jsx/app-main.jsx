// Main app entry — wires routes, tweaks, and renders pages

const App = () => {
  const { route, parts, navigate } = useHashRoute();
  const [values, setTweak] = useTweaks(/*EDITMODE-BEGIN*/{
    "theme": "light",
    "accent": "indigo",
    "density": "comfortable",
    "font": "inter",
    "sidebarWidth": 280,
    "role": "admin"
  }/*EDITMODE-END*/);

  // Apply tweaks to root
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', values.theme);
    document.documentElement.setAttribute('data-accent', values.accent);
    document.documentElement.setAttribute('data-density', values.density);
    if (values.font === 'system') {
      document.documentElement.style.setProperty('--font-sans', 'system-ui, -apple-system, sans-serif');
    } else if (values.font === 'brand') {
      document.documentElement.style.setProperty('--font-sans', 'ShanHai GuSong, Songti SC, serif');
    } else {
      document.documentElement.style.setProperty('--font-sans', 'Inter, system-ui, sans-serif');
    }
    document.documentElement.style.setProperty('--chat-sidebar-w', values.sidebarWidth + 'px');
  }, [values]);

  // Determine page
  const isLogin = parts[0] === 'login';
  const isChat = parts[0] === 'chat';
  const isShare = parts[0] === 'share';
  const isResult = parts[0] === 'result';
  const showFloatingNav = !isLogin && !isShare;

  let page;
  if (isLogin) {
    page = <LoginPage navigate={navigate} />;
  } else if (parts[0] === 'chat') {
    page = <ChatPage navigate={navigate} sessionId={parts[1]} />;
  } else if (parts[0] === 'result') {
    page = <ResultPage navigate={navigate} jobId={parts[1]} />;
  } else if (parts[0] === 'history') {
    page = <HistoryPage navigate={navigate} />;
  } else if (parts[0] === 'kb') {
    page = <KbPage navigate={navigate} />;
  } else if (parts[0] === 'skills') {
    page = <SkillsPage navigate={navigate} skillId={parts[1]} />;
  } else if (parts[0] === 'share') {
    page = <SharePage navigate={navigate} token={parts[1]} />;
  } else if (parts[0] === 'admin' && parts[1] === 'sources') {
    page = <SourceProbePage navigate={navigate} />;
  } else {
    page = <HomePage navigate={navigate} />;
  }

  return (
    <div className="app" data-screen-label={parts[0] || 'home'}>
      <div className="app-main">
        {page}
      </div>
      {showFloatingNav && <FloatingNav route={route} navigate={navigate} role={values.role} />}
      <TweaksPanel title="Tweaks">
        <TweakSection title="主题">
          <TweakRadio label="模式"
            value={values.theme}
            onChange={v => setTweak('theme', v)}
            options={[
              { value: 'light', label: '浅色' },
              { value: 'dark', label: '深色' },
            ]}
          />
          <TweakRadio label="主题色"
            value={values.accent}
            onChange={v => setTweak('accent', v)}
            options={[
              { value: 'violet', label: '紫色' },
              { value: 'indigo', label: '靛蓝' },
              { value: 'copper', label: '铜色' },
            ]}
          />
        </TweakSection>
        <TweakSection title="布局">
          <TweakRadio label="信息密度"
            value={values.density}
            onChange={v => setTweak('density', v)}
            options={[
              { value: 'compact', label: '紧凑' },
              { value: 'comfortable', label: '舒适' },
            ]}
          />
          <TweakSlider label="侧边栏宽度"
            min={220} max={360} step={20}
            value={values.sidebarWidth}
            onChange={v => setTweak('sidebarWidth', v)}
            unit="px"
          />
        </TweakSection>
        <TweakSection title="角色权限">
          <TweakRadio label="当前用户角色"
            value={values.role}
            onChange={v => setTweak('role', v)}
            options={[
              { value: 'user', label: '普通用户' },
              { value: 'admin', label: '管理员' },
            ]}
          />
        </TweakSection>
        <TweakSection title="字体">
          <TweakRadio label="UI 字体"
            value={values.font}
            onChange={v => setTweak('font', v)}
            options={[
              { value: 'inter', label: 'Inter' },
              { value: 'system', label: '系统' },
              { value: 'brand', label: '品牌字' },
            ]}
          />
        </TweakSection>
        <TweakSection title="导航 · 跳转到">
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
            {[
              ['/', '首页'],
              ['/login', '登录页'],
              ['/chat/sess-3', 'AI 对话'],
              ['/result/job-1', '结果页'],
              ['/history', '历史记录'],
              ['/kb', '知识库'],
              ['/skills', '技能管理'],
              ['/share/k7f2a9c1', '分享页'],
              ['/admin/sources', '源探测 · admin'],
            ].map(([path, label]) => (
              <button key={path}
                onClick={() => navigate(path)}
                style={{
                  padding: '6px 10px', fontSize: 12,
                  background: route === path ? 'var(--accent-soft)' : 'var(--bg-raised)',
                  color: route === path ? 'var(--accent)' : 'var(--text-primary)',
                  border: '1px solid var(--border-subtle)',
                  borderRadius: 6, cursor: 'pointer', fontFamily: 'inherit',
                }}>
                {label}
              </button>
            ))}
          </div>
        </TweakSection>
      </TweaksPanel>
    </div>
  );
};

ReactDOM.createRoot(document.getElementById('root')).render(<App />);
