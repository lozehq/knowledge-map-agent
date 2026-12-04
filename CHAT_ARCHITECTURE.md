# 日常对话模式 - 架构设计

## 核心能力矩阵


| 能力           | 实现方式                                         | 优先级 |
| ------------ | -------------------------------------------- | --- |
| 对话界面         | Vue 3 + markstream-vue (流式Markdown渲染)        | P0  |
| SSE流式输出      | FastAPI StreamingResponse + 前端ReadableStream | P0  |
| 上下文管理        | 后端会话存储(SQLite) + 滑动窗口压缩                      | P0  |
| 历史对话         | 数据库持久化 + 分页加载                                | P0  |
| 文件上传         | PDF/DOCX/图片 → 服务端解析 → 多模态发送                  | P0  |
| Tool Calling | OpenAI Function Calling协议 + ReAct循环          | P1  |
| 联网搜索         | 内置工具: web_search (SearXNG/DuckDuckGo)        | P1  |
| 知识库RAG       | 文档→向量化→相似度检索→注入上下文                           | P1  |
| 技能系统         | JSON配置驱动的工具注册+动态加载                           | P2  |


## 技术选型（基于2026最新实践）

### 后端 (FastAPI)

```
POST /api/chat/send          → SSE流式对话(含tool calling循环)
GET  /api/chat/sessions       → 会话列表
GET  /api/chat/sessions/:id   → 会话详情+消息
POST /api/chat/sessions       → 创建会话
DELETE /api/chat/sessions/:id → 删除会话

POST /api/chat/upload         → 文件上传(PDF/DOCX/图片)
GET  /api/tools               → 可用工具列表
POST /api/tools/:name/config  → 工具配置

POST /api/kb/upload           → 知识库文档上传
GET  /api/kb/list             → 知识库列表
POST /api/kb/query            → 知识库检索
```

### 前端 (Vue 3)

- **markstream-vue**: 流式Markdown渲染(代码高亮+Mermaid+KaTeX)
- **对话组件**: 消息气泡+工具调用卡片+文件预览
- **Pinia**: 会话状态管理

## 数据模型

```sql
-- 对话会话
CREATE TABLE chat_sessions (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    title VARCHAR(100),
    model VARCHAR(100),
    system_prompt TEXT,
    kb_ids JSON,              -- 关联的知识库ID
    tool_config JSON,         -- 启用的工具配置
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP
);

-- 对话消息
CREATE TABLE chat_messages (
    id INTEGER PRIMARY KEY,
    session_id INTEGER REFERENCES chat_sessions(id),
    role VARCHAR(20),         -- user/assistant/system/tool
    content TEXT,
    tool_calls JSON,          -- function calling请求
    tool_call_id VARCHAR(50), -- tool响应关联
    files JSON,               -- 附件信息
    tokens_used INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 知识库
CREATE TABLE knowledge_bases (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    name VARCHAR(100),
    description TEXT,
    doc_count INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 知识库文档块(向量化后)
CREATE TABLE kb_chunks (
    id INTEGER PRIMARY KEY,
    kb_id INTEGER REFERENCES knowledge_bases(id),
    content TEXT,
    embedding BLOB,           -- 向量
    source_file VARCHAR(255),
    chunk_index INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 工具注册表
CREATE TABLE tools (
    id INTEGER PRIMARY KEY,
    name VARCHAR(50) UNIQUE,
    display_name VARCHAR(100),
    description TEXT,
    parameters_schema JSON,    -- OpenAI function calling格式
    handler_type VARCHAR(20),  -- builtin/http/python
    handler_config JSON,       -- 执行配置
    is_active BOOLEAN DEFAULT TRUE
);
```

## Tool Calling 架构 (ReAct循环)

```
用户消息 → FastAPI
    ↓
构建messages(含system prompt + 知识库上下文 + 历史消息)
    ↓
调用LLM API(stream=true, tools=可用工具列表)
    ↓
├─ 普通content → SSE流式推送到前端
├─ tool_calls → 
│   ├─ 前端显示"正在调用工具: xxx"
│   ├─ 后端执行工具(web_search/code_run/kb_query等)
│   ├─ 工具结果追加到messages
│   └─ 重新调用LLM(带工具结果) → 继续流式输出
└─ finish_reason=stop → 完成
```

## 内置工具清单


| 工具名        | 类型      | 描述                   |
| ---------- | ------- | -------------------- |
| web_search | builtin | 联网搜索(DuckDuckGo API) |
| url_fetch  | builtin | 获取网页内容               |
| code_run   | builtin | Python代码执行沙箱         |
| kb_query   | builtin | 知识库语义检索              |
| image_gen  | http    | 图片生成(调外部API)         |
| calculator | builtin | 数学计算                 |
| datetime   | builtin | 日期时间查询               |


## 文件处理流程

```
前端上传文件 → FastAPI /api/chat/upload
    ↓
├─ PDF → PyMuPDF → 逐页提取文字+渲染图片为base64
├─ DOCX → python-docx → 提取文字+表格
├─ XLSX → openpyxl → 提取表格数据
├─ 图片 → 直接base64编码
    ↓
返回 {fileId, type, text, images:[base64...]}
    ↓
对话时: 文字注入user message, 图片作为image_url多模态发送
```

## 实施计划

### Phase 3A: 基础对话 (核心)

1. 后端: chat_sessions + chat_messages 模型
2. 后端: /api/chat/send SSE流式接口
3. 后端: 上下文管理(滑动窗口)
4. 前端: ChatView.vue 对话页面
5. 前端: markstream-vue 流式渲染
6. 前端: 会话管理侧边栏

### Phase 3B: 文件+工具 (增强)

1. 后端: 文件上传+解析服务
2. 后端: Tool Calling ReAct循环
3. 后端: 内置工具(web_search, calculator, datetime)
4. 前端: 文件上传组件+预览
5. 前端: 工具调用卡片组件

### Phase 3C: 知识库 (高级)

1. 后端: 知识库管理+文档向量化
2. 后端: 语义检索+上下文注入
3. 前端: 知识库管理页面

