from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, Boolean
from sqlalchemy.sql import func
from ..database import Base

class Generation(Base):
    __tablename__ = 'generations'
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    input_text = Column(Text)
    template_type = Column(String(30))
    model_used = Column(String(100))
    source_idx = Column(Integer, nullable=False, default=0)
    result_html = Column(Text)
    tokens_used = Column(Integer, default=0)
    duration_ms = Column(Integer, default=0)
    created_at = Column(DateTime, server_default=func.now())
    # R3++ (2026-04-26): URL-safe random token (secrets.token_urlsafe(16) ≈ 22 字符,
    # ~96 bits entropy, 不可枚举). 公开访问 /api/share/{token} 时只用这个查, 不暴露
    # 顺序的 generations.id. nullable=True 兼容旧记录(老记录 share_token=NULL,
    # 还没分享, 之后用户在 ResultView 点 "复制分享链接" 时再 lazy-生成).
    share_token = Column(String(32), unique=True, index=True, nullable=True)
    # R3++ (2026-04-26 续): 后台异步生成任务 — 整套生成搬到后端 Node subprocess 跑,
    # 客户端断开 / 关闭 tab / 切路由都不影响. 字段全部带 default 值兼容老记录
    # (老记录创建时同步生成成功, 默认 status='done').
    #
    # status 状态流转:
    #   queued  → running → done
    #                    → failed
    #   queued → failed (用户取消未启动)
    #   running → failed (subprocess 崩 / 取消 / pm2 重启遗孤)
    status = Column(String(16), nullable=False, default='done', index=True)
    # 用户可见的进度文案 — "Agent 5/24: XX设计师" / "排队中(前面 1 个)" / "正在拼装 HTML"
    progress = Column(String(120), nullable=False, default='')
    # LLM 流式输出累积 (content / reasoning 分别存),
    # ResultView 在 status='running' 时拿 streamText 做"流式回放"效果,
    # 完成后保留作 audit / debug.
    stream_text = Column(Text, nullable=False, default='')
    think_text = Column(Text, nullable=False, default='')
    # 失败原因 — 给 UI 展示, 不暴露 traceback (脱敏后的简述)
    error_msg = Column(String(500), nullable=False, default='')
    # 时间戳: created_at = 入队时间, started_at = 进入 running, completed_at = done/failed
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    # R3++ (2026-04-27): 该任务是否走联网工具循环 (web_search / fetch_url / ...).
    # 默认 False: 控制延时 + token 成本; 用户在 HomeView "联网" 开关主动开启.
    # 老记录默认 0/False, ResultView 据此决定是否显示 "已联网" 徽章.
    enable_tools = Column(Boolean, nullable=False, default=False)
    # R4 (2026-05-02): 该任务是否走 orchestrator-worker (6 dimension agent 并行)
    # 替代单 SEARCHER. 默认 False — 单 agent 路径更稳, orchestrator 是企业调查的
    # 优化路径. job_runner 启动前读 gen.orchestrator 透传给 worker cfg.orchestrator,
    # 旧 KM_ORCHESTRATOR 环境变量保留为"覆盖开关": env=1 时强制开 (不论行内值),
    # 用于运维一键打开;env 不设时按行内值走. 老记录默认 0/False = 与历史行为兼容.
    orchestrator = Column(Boolean, nullable=False, default=False)
