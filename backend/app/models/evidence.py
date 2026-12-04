"""Evidence corpus 表 — Two-Phase Pipeline 的 Phase 1 持久化层.

每个 enableTools=true 的 generation job 会在 Phase 1 (Searcher Agent) 阶段
触发多轮工具调用 (web_search / fetch_url / wechat_search / aiqicha 等),
每次工具调用结果都 persist 到本表,作为 Phase 2 (Extractor Agent) 的
原始资料来源。

设计意图:
  - **解耦工具调用 → 报告生成**:LLM 不再"边搜边写"导致 context 塞满 tool
    results 后写报告时挤掉早期搜到的细节;改成 Phase 1 只搜 + Phase 2 只读
    corpus 写报告。
  - **可审计 / 可回放**:用户能溯源"AI 真的搜到了哪些信息",报告漏掉某条
    数据时可以追到原始 search result。
  - **跨 job 复用潜力**:未来同一个企业被多人调研,corpus 可缓存 24h 复用
    (留作 P12,当前先 per-job 隔离)。

字段说明:
  - source_type: 高层分类 — search / scrape / industry_db / official 等
  - tool_name: 具体工具名 — web_search / fetch_url / wechat_search / aiqicha_lookup
  - query: 触发该 evidence 的搜索 query (web_search 等); fetch_url 类没有
  - url: 单条结果的目标 URL
  - title / snippet: 搜索结果摘要 (web_search 返回的)
  - full_text: 完整页面内容 (fetch_url / wechat_fetch 返回的); 上限 100KB 防爆
  - metadata: 原始工具返回的剩余字段 (engine / hit_count / source_score / ...)
              JSON 序列化存. Phase 2 prompt 用得到的辅助信息
  - retrieved_at: 抓取时间. Phase 2 在 corpus dump 时按这个排序

注意:
  - job_id 加了 ON DELETE CASCADE — generation 被删 evidence 自动清,
    避免孤儿记录占空间.
  - full_text 长度上限 100_000 字符,超过截断 + 加省略标记,LLM 用不上原始全文.
  - 索引 (job_id, retrieved_at) 让 Phase 2 拉 corpus 时按时间顺序快.
"""
from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, Index
from sqlalchemy.sql import func

from ..database import Base


class Evidence(Base):
    __tablename__ = 'evidence'

    id = Column(Integer, primary_key=True, autoincrement=True)
    # CASCADE: 删除 generation 时自动清 corpus,避免孤儿
    job_id = Column(
        Integer,
        ForeignKey('generations.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    # 高层分类: search / scrape / industry_db / official / wechat / other
    source_type = Column(String(32), nullable=False, default='search')
    # 具体工具名: web_search / fetch_url / wechat_search / aiqicha_lookup / ...
    tool_name = Column(String(64), nullable=False)
    # 触发该条 evidence 的 query (web_search/wechat_search 有,fetch_url 类是空)
    query = Column(String(500), nullable=True)
    url = Column(String(2000), nullable=True)
    title = Column(String(500), nullable=True)
    snippet = Column(Text, nullable=True)
    # 完整页面内容 (fetch_url / wechat_fetch). 上限 100KB,超过截断
    full_text = Column(Text, nullable=True)
    # 原始 tool result 剩余字段 (JSON 序列化): engine / hit_count / source_score / ...
    extra_meta = Column(Text, nullable=True)
    retrieved_at = Column(DateTime, server_default=func.now(), nullable=False)


# 联合索引: Phase 2 按时间序拉 corpus 用,jobId 单独索引已有
Index('ix_evidence_job_time', Evidence.job_id, Evidence.retrieved_at)
