# 新视界 Agent · Skill Builder 架构文档

> 版本: v1.0  · 日期: 2026-04-25  · 状态: 待评审 → 实施

---

## 0. 前言

### 0.1 名词约定
- **skill** — 一个独立的 AI 能力包，对应文件系统的 `skills/<slug>/SKILL.md` + `references/` + `assets/`
- **skill-builder** — 本文档定义的"通过聊天方式制作 skill"的功能；本身也以一个 meta-skill 形式存在
- **system skill** — 我们已经写好的 9 个公共 skill（`ai-knowledge-decomposition` / `ppt-course-designer` / `ppt-content-crafter` 等）
- **user skill** — 普通用户通过 skill-builder 自建的私有 skill

### 0.2 三合一定位
本架构同时服务三类用户，**复用同一份数据模型 + API 路由**，通过角色和功能开关切分可见性：

| 定位 | 用户 | 核心需求 | 类比产品 | Sprint 优先级 |
|---|---|---|---|---|
| 内部使用 | 公司内部业务团队 | 快速试错、复用 system skill 改一改就用 | 字节扣子 (Coze) | Sprint 1 |
| 质量驱动 | 资深 prompt 工程师 | 让 AI 帮我写更高质量 skill、有评测有版本 | Anthropic skill-creator | Sprint 2 |
| 外部产品 | 长尾 SaaS 用户 | 自己造 skill、打包分享、市场流通 | Coze Marketplace / HF Spaces | Sprint 3 |

### 0.3 核心设计原则
1. **零回归**：现有 9 个 system skill 必须 0 改动可用，`skill_loader.py` 完全不动
2. **dogfood**：skill-builder 功能本身是一个 meta-skill；第一版手写，之后可让 skill-builder 用自己生成新版本
3. **AI-first**：每一个高摩擦操作（写 frontmatter / 起 slug / 写工作流）都有 AI 辅助选项；用户永远不需要直接接触 YAML
4. **写时校验**：所有路径、slug、上传文件都在写入时校验，避免攻击面在调用时才暴露
5. **可观测**：每个 skill 调用都计入 `调用次数`、`平均延迟`、`token 消耗`，是后续评测和淘汰冷门 skill 的依据

---

## 1. 系统架构

### 1.1 整体分层

```
┌──────────────────────────────────────────────────────────────┐
│  Frontend (Vue 3 + Vite)                                     │
│  ┌──────────────┐  ┌────────────────┐  ┌──────────────────┐  │
│  │ ChatView.vue │  │ SkillsView.vue │  │ SkillEditor.vue  │  │
│  │  (现有)      │  │  (新)          │  │  (新)            │  │
│  └──────────────┘  └────────────────┘  └──────────────────┘  │
└─────────────────────────┬────────────────────────────────────┘
                          │ HTTP / SSE
┌─────────────────────────▼────────────────────────────────────┐
│  Backend (FastAPI)                                            │
│  ┌────────────┐  ┌──────────┐  ┌──────────────┐               │
│  │ chat.py    │  │ skills.py│  │ marketplace  │               │
│  │  (现有,改) │  │  (新)    │  │  .py (新)    │               │
│  └────────────┘  └──────────┘  └──────────────┘               │
│         │              │                │                     │
│  ┌──────▼──────────────▼────────────────▼──────┐              │
│  │  services/                                   │              │
│  │  ┌──────────────┐  ┌─────────────────┐      │              │
│  │  │ skill_loader │  │ skill_writer    │ (新) │              │
│  │  │  (现有,不变) │  │ skill_version   │ (新) │              │
│  │  │              │  │ skill_eval      │ (新) │              │
│  │  └──────────────┘  └─────────────────┘      │              │
│  │  tools/ (现有 + 新)                          │              │
│  └────────────┬─────────────────────────────────┘              │
└───────────────┼───────────────────────────────────────────────┘
                │
┌───────────────▼───────────────────────────────────────────────┐
│  Storage                                                      │
│  ┌────────────────────────┐    ┌────────────────────────────┐ │
│  │ 文件系统 skills/       │    │ SQLite (aiosqlite)         │ │
│  │  ├── <system_slug>/    │    │  ├── chat_session (现有)   │ │
│  │  ├── _user/<uid>/...   │    │  ├── chat_message (现有)   │ │
│  │  └── _published/*.zip  │    │  ├── skill (新)            │ │
│  └────────────────────────┘    │  ├── skill_version (新)    │ │
│                                 │  └── skill_eval (新)       │ │
│                                 └────────────────────────────┘ │
└───────────────────────────────────────────────────────────────┘
```

### 1.2 技术栈复用

| 层 | 现有 | 新增 | 备注 |
|---|---|---|---|
| 前端框架 | Vue 3 + Vite + Pinia | — | 无新增 |
| 编辑器 | (无) | Monaco Editor | 比 CodeMirror 在 frontmatter 高亮上更稳，约 3MB，按路由懒加载 |
| 后端 | FastAPI + SQLAlchemy async + aiosqlite | — | 无新增 |
| LLM | ModelScope DeepSeek-V4-Pro (别名 `claude-opus-4.6`) | + Elysiver (待加) | 多服务商热切换 |
| 文件存储 | 本地 fs | — | 不引入对象存储；如需后续迁移到 OSS 走 `services/storage_adapter.py` 抽象 |
| 打包 | (无) | Python `zipfile` 标准库 | Sprint 3 才用 |

---

## 2. 数据模型

### 2.1 文件系统层

```
skills/
├── ai-knowledge-decomposition/    ← system skill (read-only, owner_user_id=0)
│   ├── SKILL.md
│   ├── references/
│   └── assets/
├── ppt-course-designer/            ← system skill
├── ...                             ← 其余 7 个 system skill
│
├── _user/                          ← 新增：用户自建 skill 根
│   └── <owner_user_id>/
│       └── <skill_slug>/           ← 私有 / 团队 / 公开 skill
│           ├── SKILL.md
│           ├── references/
│           ├── assets/
│           └── _versions/          ← 版本快照（用户不可见，由后端管理）
│               ├── v1.tar.gz
│               ├── v2.tar.gz
│               └── ...
│
└── _published/                     ← 新增：公开市场快照（zip 包）
    └── <slug>-<version>.zip
```

**说明**：
- `_user/` 和 `_published/` 用下划线前缀避免和真实 slug 冲突
- system skill 数据库里 `owner_user_id=0` + `fs_path=skills/<slug>`；user skill 是 `fs_path=skills/_user/<uid>/<slug>`
- `_versions/` 由后端写入，前端从不直接读，永远走 API

### 2.2 数据库 Schema 增量

```sql
-- 现有 chat_session/chat_message 表保持不变

CREATE TABLE skill (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    slug            TEXT UNIQUE NOT NULL,        -- URL 安全 slug
    owner_user_id   INTEGER NOT NULL,            -- 0=系统, 否则 fk users.id
    name            TEXT NOT NULL,               -- 显示名（可中文）
    description     TEXT,                        -- 一句话描述
    visibility      TEXT NOT NULL DEFAULT 'private',  -- private/team/public
    fs_path         TEXT NOT NULL,               -- 在文件系统的相对路径
    current_ver     INTEGER NOT NULL DEFAULT 1,  -- 指向最新 version_no
    tags            TEXT,                        -- JSON 数组 ["#PPT","#写作"]
    install_count   INTEGER NOT NULL DEFAULT 0,  -- marketplace 安装数
    call_count      INTEGER NOT NULL DEFAULT 0,  -- 累计调用次数
    avg_latency_ms  INTEGER NOT NULL DEFAULT 0,  -- 滚动均值
    is_deleted      INTEGER NOT NULL DEFAULT 0,  -- 软删除
    created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_skill_owner ON skill(owner_user_id, is_deleted);
CREATE INDEX idx_skill_visibility ON skill(visibility, is_deleted);

CREATE TABLE skill_version (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_id        INTEGER NOT NULL REFERENCES skill(id) ON DELETE CASCADE,
    version_no      INTEGER NOT NULL,            -- 1, 2, 3 ... 单调递增
    content_hash    TEXT NOT NULL,               -- SKILL.md + references 的 sha256
    snapshot_path   TEXT NOT NULL,               -- _versions/v<n>.tar.gz
    commit_msg      TEXT,                        -- 用户填的备注
    created_by      INTEGER REFERENCES users(id),
    created_at      DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(skill_id, version_no)
);

CREATE INDEX idx_version_skill ON skill_version(skill_id, version_no DESC);

CREATE TABLE skill_eval (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_id            INTEGER NOT NULL,
    version_no          INTEGER NOT NULL,        -- 跑哪个版本
    case_title          TEXT NOT NULL,           -- 用例标题
    golden_input        TEXT NOT NULL,           -- 测试输入
    expected_keywords   TEXT,                    -- 期望关键词 JSON 数组
    expected_judge      TEXT,                    -- 'exact'/'contains'/'ai_judge'
    actual_output       TEXT,                    -- 实跑结果
    pass                INTEGER,                 -- 0/1
    latency_ms          INTEGER,
    tokens_used         INTEGER,
    run_at              DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_eval_skill_ver ON skill_eval(skill_id, version_no, run_at DESC);

-- 用户表（如已存在则 ALTER 添加字段；当前项目仅 admin 单账号 + JWT，可补建）
-- 简化版 users 表：
CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    username        TEXT UNIQUE NOT NULL,
    role            TEXT NOT NULL DEFAULT 'user',  -- admin/user
    team_id         INTEGER,
    created_at      DATETIME DEFAULT CURRENT_TIMESTAMP
);
```

### 2.3 SKILL.md frontmatter 扩展

向后兼容，新字段都是 optional：

```yaml
---
# 现有字段
name: weekly-report-gen
description: 把工作日志整理成给上级看的周报
use_cases:
  - 周五下午整理本周流水账日志
  - 月底汇总四周内容做月报底稿

# 已存在(本周新增)
inline_references: none           # none/all/[文件名列表]

# 新增 (Sprint 2 启用)
allowed_tools:                    # 工具白名单，空数组 = 全开（向后兼容）
  - load_reference
  - fetch_url
version: 0.5                      # 仅展示用，权威源是 skill_version 表
author: 李雯                      # 显示用
visibility: private               # private/team/public，权威源是 skill 表

# 新增 (Sprint 3 启用)
eval_cases: 12                    # 评测用例数（缓存字段）
last_eval_pass_rate: 0.83
---

## 何时调用此技能
...
```

---

## 3. API Surface

> 所有路由前缀 `/api/`，鉴权走现有 JWT。所有响应统一 `{ ok: true, data: ... }` 或 `{ ok: false, error: '...' }`。

### 3.1 Skill CRUD（Sprint 1）

| Method | Path | 用途 | 权限 |
|---|---|---|---|
| GET | `/api/skills` | 列出我可见的 skills（mine + team + public） | 登录 |
| GET | `/api/skills?tab=mine` | 仅我自己的 | 登录 |
| GET | `/api/skills?tab=public` | 公开 marketplace | 登录 |
| GET | `/api/skills?q=周报&tags=#写作` | 搜索 + 筛选 | 登录 |
| POST | `/api/skills` | 创建空 skill 或从 wizard 创建 | 登录 |
| GET | `/api/skills/:slug` | 读 SKILL.md + 元数据 | 可见性检查 |
| PUT | `/api/skills/:slug` | 整体保存（草稿，不创建版本） | owner |
| DELETE | `/api/skills/:slug` | 删除（软删除） | owner |

**示例**：
```http
POST /api/skills
{
  "slug": "weekly-report-gen",
  "name": "周报生成器",
  "description": "把工作日志整理成给上级看的周报",
  "skill_md": "---\nname: weekly-report-gen\n...",
  "from_wizard": true,
  "wizard_session_id": "ws_abc123"
}
```

### 3.2 Versioning（Sprint 2）

| Method | Path | 用途 |
|---|---|---|
| GET | `/api/skills/:slug/versions` | 版本列表 |
| POST | `/api/skills/:slug/versions` | 创建快照（commit），body: `{commit_msg}` |
| GET | `/api/skills/:slug/versions/:n` | 读某版 SKILL.md |
| GET | `/api/skills/:slug/versions/:n/diff?vs=:m` | 与版本 m diff |
| POST | `/api/skills/:slug/versions/:n/rollback` | 回滚（创建新版本 = 老版本拷贝） |

### 3.3 References（Sprint 2）

| Method | Path | 用途 |
|---|---|---|
| GET | `/api/skills/:slug/references` | 列出 references |
| POST | `/api/skills/:slug/references` | 上传/创建文件，multipart 或 `{filename, content}` |
| GET | `/api/skills/:slug/references/:filename` | 读文件 |
| PUT | `/api/skills/:slug/references/:filename` | 更新 |
| DELETE | `/api/skills/:slug/references/:filename` | 删除 |

### 3.4 Debug & Eval（Sprint 1 + 3）

| Method | Path | 用途 |
|---|---|---|
| POST | `/api/skills/:slug/debug` | SSE 调试聊天，body: `{messages, draft_skill_md?}` 草稿优先 |
| GET | `/api/skills/:slug/evals` | 评测用例列表 |
| POST | `/api/skills/:slug/evals` | 新增用例 |
| POST | `/api/skills/:slug/evals/run` | 跑全部，body: `{version_no, base_version_no?}` |
| GET | `/api/skills/:slug/evals/compare?from=v1&to=v2` | A/B 对比结果 |

### 3.5 Marketplace（Sprint 3）

| Method | Path | 用途 |
|---|---|---|
| GET | `/api/skills/:slug/export` | 下载 zip |
| POST | `/api/skills/import` | 上传 zip 安装，multipart |
| GET | `/api/marketplace` | 浏览公开 skill |
| POST | `/api/marketplace/:slug/install` | 一键安装到我的 skills |

### 3.6 Wizard（Sprint 1）

```http
POST /api/skill-wizard/start
→ { wizard_session_id, first_message }

POST /api/skill-wizard/:wsid/turn
{ user_message }
→ SSE: { type: 'reply', content }
   SSE: { type: 'draft_update', field, value }   ← 实时同步右侧草稿
   SSE: { type: 'step_advance', step: 2 }
```

底层走现有 `chat.py` 流程，但绑定一个特殊的 system skill `_skill-builder`。

---

## 4. 前端路由与组件

### 4.1 路由表

```
/                       → 现有聊天主界面
/skills                 → SkillsView.vue       (新, Sprint 1)
/skills/new             → SkillCreateWizard.vue(新, Sprint 1)
/skills/:slug           → SkillEditor.vue      (新, Sprint 1)
/skills/:slug/versions  → SkillVersionDrawer 模式 (Sprint 2, 不独立路由)
/skills/:slug/evals     → SkillEvalsView.vue   (新, Sprint 3)
/marketplace            → MarketplaceView.vue  (新, Sprint 3)
```

### 4.2 关键组件

| 组件 | 文件 | 职责 | Sprint |
|---|---|---|---|
| `SkillsView.vue` | views/SkillsView.vue | tab + 搜索 + 卡片网格 | 1 |
| `SkillCard.vue` | components/SkillCard.vue | 单张 skill 卡片 | 1 |
| `SkillCreateWizard.vue` | views/SkillCreateWizard.vue | 4 步对话引导 | 1 |
| `SkillEditor.vue` | views/SkillEditor.vue | 三栏布局壳 | 1 |
| `SkillFileTree.vue` | components/SkillFileTree.vue | 左栏文件树 | 1 |
| `SkillMarkdownEditor.vue` | components/SkillMarkdownEditor.vue | Monaco 中栏 + 可视化 frontmatter 切换 | 1 |
| `SkillFrontmatterForm.vue` | components/SkillFrontmatterForm.vue | 可视化表单（替代 YAML） | 1 |
| `SkillDebugPane.vue` | components/SkillDebugPane.vue | 右栏调试 chat（复用 ChatView 的 SSE 逻辑） | 1 |
| `SkillVersionDrawer.vue` | components/SkillVersionDrawer.vue | 版本时间轴 + diff | 2 |
| `SkillReferencesView.vue` | components/SkillReferencesView.vue | references 管理 | 2 |
| `SkillToolMounter.vue` | components/SkillToolMounter.vue | 工具 checkbox 配置 | 2 |
| `SkillEvalsView.vue` | views/SkillEvalsView.vue | 评测仪表板 | 3 |
| `MarketplaceView.vue` | views/MarketplaceView.vue | 公开市场 | 3 |
| `SkillImportDialog.vue` | components/SkillImportDialog.vue | zip 导入 | 3 |

### 4.3 Store（Pinia）

```js
// stores/skill.js
export const useSkillStore = defineStore('skill', {
  state: () => ({
    list: [],                    // 当前 tab 下的 skill 列表
    activeSlug: null,
    activeSkillMd: '',           // 当前编辑器内容
    activeFrontmatter: {},       // 解析后的 frontmatter
    draftDirty: false,
    debugMessages: [],           // 当前调试会话
    versions: [],                // skill_version 表镜像
  }),
  actions: {
    async fetchList(tab, filter) {...},
    async load(slug) {...},
    async saveDraft() {...},
    async commitVersion(msg) {...},
    async rollback(versionNo) {...},
    async runDebug(userMsg) {...},
    async runEvals(baseVer, targetVer) {...},
  }
})
```

---

## 5. 后端服务层

### 5.1 新增文件清单

```
backend/app/
├── routers/
│   ├── skills.py                       (新, Sprint 1)
│   ├── skill_wizard.py                 (新, Sprint 1)
│   └── marketplace.py                  (新, Sprint 3)
├── models/
│   └── skill.py                        (新, Sprint 1，含 Skill/SkillVersion/SkillEval ORM)
├── services/
│   ├── skill_loader.py                 (现有，不变)
│   ├── skill_writer.py                 (新, Sprint 1)
│   ├── skill_version.py                (新, Sprint 2)
│   ├── skill_eval.py                   (新, Sprint 3)
│   ├── skill_export.py                 (新, Sprint 3)
│   └── skill_wizard.py                 (新, Sprint 1)
└── tools/
    └── (现有工具)
```

### 5.2 关键服务接口

#### `skill_writer.py`
```python
async def create_skill(owner_id: int, slug: str, name: str,
                       description: str, skill_md: str,
                       visibility: str = 'private') -> Skill:
    # 1. slug 校验 ^[a-z0-9-]+$ 且不冲突
    # 2. fs_path 拼出来必须落在 skills/_user/<owner_id>/ 下
    # 3. 写 SKILL.md 文件 + 创建 references/ 目录
    # 4. 写 skill 表 + skill_version v1
    # 5. 返回 Skill ORM

async def save_draft(slug: str, owner_id: int, skill_md: str) -> None:
    # 仅写 SKILL.md，不创建版本
    # 5 秒 debounce（前端 + 后端双层）

async def delete_skill(slug: str, owner_id: int) -> None:
    # 软删除：is_deleted=1，文件保留 30 天后 GC
```

#### `skill_version.py`
```python
async def commit_snapshot(slug: str, owner_id: int, commit_msg: str) -> SkillVersion:
    # 1. 当前 fs_path 下打 tar.gz → _versions/v<n>.tar.gz
    # 2. 计算 content_hash
    # 3. 写 skill_version 行，version_no = current_ver + 1
    # 4. 更新 skill.current_ver

async def rollback(slug: str, owner_id: int, target_ver: int) -> SkillVersion:
    # 1. 读出 _versions/v<target>.tar.gz 解压到临时目录
    # 2. 把当前未保存改动也快照成新 commit "auto-snapshot before rollback"
    # 3. 把临时目录覆写回 fs_path
    # 4. 创建新版本 = target_ver 内容的副本
```

#### `skill_eval.py`
```python
async def run_evals(slug: str, version_no: int) -> List[EvalResult]:
    # 1. 拉出该 skill 的所有 eval cases
    # 2. 并行调用 chat.py 流（最多 5 并发，避免压垮上游）
    # 3. 每个用例写 skill_eval 行
    # 4. 返回结果列表

def compare_versions(slug: str, ver_a: int, ver_b: int) -> ComparisonReport:
    # 找两版都跑过的用例集合，逐用例比较 pass/latency/tokens
```

### 5.3 现有文件的修改点

| 文件 | 修改 | Sprint |
|---|---|---|
| `chat.py` | `skill_id` 参数支持，按 frontmatter `allowed_tools` 过滤 tool registry | 2 |
| `tools/registry.py` | `execute_tool()` 已支持 ctx 注入，本次复用 | — |
| `services/skill_loader.py` | **零改动** | — |
| `auth.py` | 新增 `current_user_id` 依赖 | 1 |

---

## 6. Sprint 详细计划

### Sprint 1（2 周，MVP / 内部使用定位）

**目标**：内部业务团队能在一周内创建 + 编辑 + 调试自己的 skill。

**Backend**：
1. `models/skill.py` — Skill ORM + Alembic migration
2. `services/skill_writer.py` — create/save/delete + slug 校验
3. `services/skill_wizard.py` — 4 步引导逻辑
4. `routers/skills.py` — CRUD 5 个端点
5. `routers/skill_wizard.py` — wizard SSE 流
6. `chat.py` 微调 — 接收 `skill_id` 参数走指定 skill

**Frontend**：
7. `views/SkillsView.vue` — 列表 + 搜索 + tab
8. `views/SkillCreateWizard.vue` — 4 步对话向导
9. `views/SkillEditor.vue` — 三栏布局壳
10. `components/SkillMarkdownEditor.vue` — Monaco 集成
11. `components/SkillFrontmatterForm.vue` — 可视化表单
12. `components/SkillDebugPane.vue` — 调试面板（复用 ChatView SSE 逻辑）

**Skill**：
13. 新增 `skills/_skill-builder/SKILL.md` — meta-skill，教 AI 怎么帮人写 skill

**测试**：
14. E2E：从空状态走完 wizard → 编辑 → 调试 → 保存

### Sprint 2（2 周，质量驱动定位）

**目标**：版本化 + references 可视化管理 + 工具白名单。

**Backend**：
1. `models/skill.py` — 加 SkillVersion
2. `services/skill_version.py` — commit/rollback/diff
3. `routers/skills.py` — versions + references 端点
4. `chat.py` 改造 — 按 `allowed_tools` 过滤 tool registry
5. `tools/registry.py` — 暴露 `list_available_tools()` 给前端

**Frontend**：
6. `components/SkillVersionDrawer.vue` — 时间轴 + diff
7. `components/SkillReferencesView.vue` — 文件管理 tab
8. `components/SkillToolMounter.vue` — 工具 checkbox

**测试**：
9. 版本回滚不丢失草稿
10. allowed_tools 真正生效（写一个 evil prompt 试图调用未授权工具，应被拒）

### Sprint 3（2 周，外部产品定位）

**目标**：评测 + 打包分享 + 市场。

**Backend**：
1. `models/skill.py` — 加 SkillEval
2. `services/skill_eval.py` — 跑评测 + 比较
3. `services/skill_export.py` — zip 打包/解包，含 manifest.json + 校验
4. `routers/marketplace.py` — 浏览/安装/导出

**Frontend**：
5. `views/SkillEvalsView.vue` — 评测仪表板
6. `views/MarketplaceView.vue` — 市场
7. `components/SkillImportDialog.vue` — zip 导入

**测试**：
8. zip 防 zipslip 攻击
9. 安装后 system 不污染（检查文件落在 _user/）
10. 评测并发不压垮上游

---

## 7. 安全模型

### 7.1 路径安全
- skill 写入路径必须是 `skills/_user/<owner_id>/<slug>/`，slug 经过正则白名单 `^[a-z0-9-]{1,64}$`
- references 上传走 realpath 校验（已有 `load_reference` 实现可复用）
- zip 解压检查每个 entry 路径不出 prefix（zipslip 防御）

### 7.2 权限矩阵
| 操作 | private skill | team skill | public skill | system skill |
|---|---|---|---|---|
| 读 | owner | team_id 内 | 所有人 | 所有人 |
| 编辑 | owner | owner | owner | 不可 |
| 删除 | owner | owner | owner | 不可 |
| 调试 | owner | team 内 | 安装后调用 | 所有人 |
| 评测 | owner | owner | owner | 不可 |
| 导出 | owner | owner | 所有人 | 不可 |

### 7.3 工具滥用防御
- frontmatter `allowed_tools` 是白名单（默认空 = 等同当前所有工具，向后兼容）
- 高危工具（`fs_write` / `shell_exec` / `send_email` / `call_api`）：用户 skill 默认不能勾选，需要管理员审批
- `load_reference` 只能读自己 skill 路径下的（已有逻辑）
- `fs_read` 不暴露给 user skill（仅 system skill 可用）

### 7.4 Rate Limit
- `/api/skills/:slug/debug`: 每用户 60 req/min
- `/api/skills/:slug/evals/run`: 每 skill 1 next-run/min（评测耗 token，强约束）
- `/api/skills/import`: 每用户 5 imports/h

---

## 8. 向后兼容

| 现状 | 升级后 | 兼容方案 |
|---|---|---|
| 9 个 system skill 在 `skills/<slug>/` | 同位置不动 | `skill_loader.py` 不变 |
| SKILL.md frontmatter 现有 5-6 字段 | 新增 `allowed_tools`/`inline_references`/`version` | 全部 optional，默认值兼容 |
| `chat.py` 全工具可用 | `allowed_tools` 不为空时过滤 | 默认空 = 全开 |
| skill_id 来自 client | 新增 user skill 后路径校验 | path 拼出来必须落在 `skills/` 下 |
| 前端 `js/config.js` 写死 system skill | 改为从 `/api/skills` 拉 | 第一版可保留 fallback |
| 现有 `/api/chat` | 不变，新增 `skill_id` 参数 | 老调用不传 skill_id 走默认 |

---

## 9. 性能预算

| 操作 | 目标延迟 | 兜底 |
|---|---|---|
| `/api/skills` 列表 | < 100ms | DB 索引 + 服务端缓存 30s |
| `/api/skills/:slug` 读单个 | < 200ms | 含读 SKILL.md 文件 |
| `/api/skills/:slug/debug` 首字 token | < 3s | SSE 流，受上游 LLM 决定 |
| 自动保存 | < 500ms | 5s debounce，失焦立即触发 |
| 提交快照 | < 1s | tar.gz 压缩 1MB skill 约 100ms |
| 版本 diff | < 300ms | 用 difflib，超过 5MB 文件直接告知"过大不可比" |
| 跑评测（12 用例） | < 30s | 5 并发 |

---

## 10. 风险与开放问题

| 风险 | 缓解 | 状态 |
|---|---|---|
| Monaco 体积大（~3MB） | 按路由懒加载，仅在 `/skills/*` 下载 | 待验证 |
| 评测消耗 token | 限制 evals/run 频次，提供 token 配额提示 | Sprint 3 |
| 版本快照爆磁盘 | 每个 skill 最多保留 20 版本，自动 GC 旧的 | Sprint 2 |
| 用户 skill 互相调用 | Sprint 4 议题，先不支持 | 待定 |
| skill-builder dogfood 鸡生蛋 | 第一版手写，后续可让 skill-builder 改写自己 | Sprint 1 |
| 中文 slug | slug 强制 ASCII，name 字段允许中文 | 已设计 |
| 多人编辑同一 skill | 暂不支持，PUT 用 If-Match 防并发覆写 | Sprint 1 |

---

## 11. 实施顺序与里程碑

```
Week 1-2  Sprint 1 ─────────────── MVP 内部可用
                  Backend CRUD + Wizard + 编辑器
                  Frontend 三栏 + Wizard
                  ↓ 验收: 业务团队能造 1 个真实 skill 并日常用
Week 3-4  Sprint 2 ─────────────── 质量保障
                  版本化 + references 管理 + 工具白名单
                  ↓ 验收: 历史版本可回滚 + tools 白名单生效
Week 5-6  Sprint 3 ─────────────── 外部分发
                  评测 + zip 导出 + Marketplace
                  ↓ 验收: 至少 1 个 skill 公开发布并被另一用户安装使用
```

---

## 12. 参考文档与 ASCII 原型

- ASCII 原型详见 `docs/skill-builder-ui-prototype.md`（8 个核心屏幕 + 全局视觉规范）
- 与 `chat.py` / `skill_loader.py` 现有代码的衔接方式：见 §5
- 数据库 migration 脚本：实施时由 Alembic 生成，遵循 §2.2 schema
