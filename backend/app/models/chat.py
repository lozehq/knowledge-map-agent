from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, JSON, Boolean, Index
from sqlalchemy.sql import func
from ..database import Base

class ChatSession(Base):
    __tablename__ = 'chat_sessions'
    # M4 (2026-05-08): 复合索引匹配真实查询模式 — chat.py:911 永远 WHERE user_id=? AND is_archived=?,
    # 单列 is_archived 索引(原 index=True)是死索引(没 query 把它当 leading column 用),
    # 复合 (user_id, is_archived) 一击中目标. 这里跟 database._SQLITE_INDEX_MIGRATIONS 保持一致,
    # 让 alembic autogenerate ORM-vs-db 0 drift.
    __table_args__ = (
        Index('ix_chat_sessions_user_archived', 'user_id', 'is_archived'),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    title = Column(String(100), default='新对话')
    # R10b (2026-05-07): 历史默认 'gpt-5.4' 不在生产 SiliconFlow source.MODELS 里,
    # 老 client/直接 ORM 创建会话时若不显式指定 model 字段, 用户重发立即 400 "服务调试中".
    # 改为生产 4 个 source 都有的真实 model.
    model = Column(String(100), default='Pro/zai-org/GLM-5.1')
    source_idx = Column(Integer, default=0)
    system_prompt = Column(Text, default='')
    tool_config = Column(JSON, default=list)
    # Last skill used in this session, so loading a history session restores
    # the skill badge + prompt. Stored at session level (not per-message)
    # because most users stick with one skill per conversation.
    last_skill_id = Column(String(80), default='', nullable=False)
    # P4 (2026-04): 滑动窗口结构化摘要。当 session 累积消息超过阈值时,
    # 后台任务把更早的轮次压缩成一段 summary 文本写到这里,
    # summary_until_msg_id 标记摘要覆盖到哪条 ChatMessage.id 为止 (含)。
    # 取上下文时: [system summary] + msgs where id > summary_until_msg_id。
    # 详见 services/history_summarizer.py。
    summary = Column(Text, default='', nullable=False)
    summary_until_msg_id = Column(Integer, default=0, nullable=False)
    active_kb_ids = Column(JSON, default=list, nullable=True)
    # 2026-05-04 (commit 5h Phase 2): 软删除/归档. 默认 False=活跃会话, 用户在
    # ChatPage 删除模态框点"改为归档"时翻转为 True. 归档的会话默认从 sidebar
    # 列表过滤掉(GET /api/chat/sessions ?archived=false), 但消息和元数据保留 —
    # 之后用 ?archived=true 可单独查归档列表恢复.
    is_archived = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

class ChatMessage(Base):
    __tablename__ = 'chat_messages'
    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey('chat_sessions.id', ondelete='CASCADE'), nullable=False, index=True)
    role = Column(String(20), nullable=False)
    content = Column(Text, default='')
    # P1-2: 持久化推理模型(o1 / DeepSeek-R1 / claude-thinking 等)的思考过程。
    # 单独列存,不混进 content,这样:
    #   - 前端可以独立渲染折叠"思考"区域(避免污染主消息)
    #   - 历史消息进 LLM history 时可选择剥离(节省 token,过去的 thinking 对当前推理无用)
    #   - 离线分析师能直接 SELECT 这一列做 reasoning 质量统计
    reasoning_content = Column(Text, nullable=True)
    tool_calls = Column(JSON, nullable=True)
    tool_call_id = Column(String(50), nullable=True)
    files = Column(JSON, nullable=True)
    tokens_used = Column(Integer, default=0)
    usage = Column(JSON, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
