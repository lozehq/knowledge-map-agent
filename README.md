<div align="center">

<img src="./demo/cover.png" alt="Knowledge Map Agent · 企业级 AI 深度研究与政策知识图谱平台" width="100%" />

# Knowledge Map Agent · 知识地图智能研究平台

**一站式开源企业级 AI 深度研究、全景知识地图、六维企业尽调与 WebGL 政策知识图谱平台**

[![License: MIT](https://img.shields.io/badge/License-MIT-2563EB?style=flat-square)](./LICENSE)
[![Frontend](https://img.shields.io/badge/Frontend-React%2018%20%2B%20Vite%205%20%2B%20Sigma.js-4F46E5?style=flat-square)](#系统架构)
[![Backend](https://img.shields.io/badge/Backend-FastAPI%20%2B%20SQLAlchemy%20Async-0EA5E9?style=flat-square)](#系统架构)
[![RAG](https://img.shields.io/badge/RAG-BGE--M3%20%2F%20Jina%20Embeddings-10B981?style=flat-square)](#核心功能特性)
[![MCP](https://img.shields.io/badge/Protocol-MCP%20%2B%20Multi--Engine%20Search-7C3AED?style=flat-square)](#核心功能特性)

</div>

---

## 完整功能演示视频（1080p · 实机录制）

完整 1080p 实机操作演示（时长 `01:03`，覆盖 AI 深度研究工作台、全景知识地图、双阶段产业研报、六维企业尽调、WebGL 政策知识图谱、ReAct 多工具并行对话、私有知识库 RAG 与 Markdown 技能中心）：

- **查看 / 下载高清演示视频**：[`demo/KnowledgeMap_Agent_功能展示视频.mp4`](./demo/KnowledgeMap_Agent_%E5%8A%9F%E8%83%BD%E5%B1%95%E7%A4%BA%E8%A7%86%E9%A2%91.mp4)（1920×1080 · 30fps · H.264 · 8.85 MB · 含立体声配乐）

---

## 项目简介

**Knowledge Map Agent（知识地图）** 是面向企业研究、行业情报与合规尽调场景打造的全栈 Multi-Agent 平台。系统整合多源搜索引擎、企业工商情报接口、WebGL 政策知识图谱、私有知识库 RAG 与热加载 Markdown 技能体系，实现从日常联网问答到分钟级交互式深度研究报告的全链路交付。

---

## 核心功能特性

| 核心模块 | 技术实现与业务价值 |
|---|---|
| **双阶段研究与全景知识地图** | 采用 **Phase 1 Searcher（多源并行采集）→ Phase 2 Extractor（结构化提炼与来源溯源）** 双阶段流水线，一键生成可交互 **全景知识地图 / 概念方案 / 实施方案 / 企业尽调 / 合同审查** HTML 报告，支持在线分享与 PDF 导出。 |
| **六维企业全景尽调体系** | 围绕**工商基本信息、股权结构、核心团队、知识产权、风险合规、舆情动态**六个维度自动核查与补全检索，提供字段级可信度声明、跨源矛盾标记与溯源审计。 |
| **WebGL 政策知识图谱（Sigma.js）** | 基于 **Sigma.js + Graphology + ForceAtlas2 + Louvain 社区聚类** 构建交互式大规模政策脉络网络，支持按省市/年份多级筛选、节点关系探索与一键引入新政策原文自动构图。 |
| **ReAct 多工具智能研究对话** | 内置流式 SSE ReAct 推理循环，单轮支持多路工具并发执行（多源网页检索、正文深读、企业查询、政策收集、知识库检索），展示完整思考过程、工具调用回执与带原文链接的结构化综述。 |
| **私有知识库 RAG** | 支持 PDF、Word（DOCX）、Excel（XLSX）、TXT/MD 多格式解析与 1024 维语义分块向量检索（适配 BGE-M3 / Jina Embeddings），在对话与报告生成时按相关性自动注入上下文。 |
| **热加载 Markdown 技能中心** | 通过 `SKILL.md` 与 `references/` 目录声明式定义专家工作流技能，支持内存缓存热加载、在线编辑提示词与一键带入新对话试运行。 |
| **企业级安全与可观测性** | 内置 HttpOnly Refresh Cookie + JWT 双令牌轮换认证、SSRF URL 白名单与内网段拦截、DOMPurify HTML 净化、slowapi 接口限流及全链路工具调用审计日志。 |

---

## 系统架构

```mermaid
flowchart TB
    subgraph FE["前端 SPA（React 18 + Vite 5 + Sigma.js）"]
        F1["AI 研究工作台<br/>知识地图 / 研报 / 尽调"]
        F2["WebGL 政策知识图谱<br/>ForceAtlas2 + Louvain"]
        F3["ReAct 智能体对话<br/>SSE 流式 + 工具卡片"]
        F4["私有知识库 RAG &<br/>热加载 Markdown 技能"]
    end

    subgraph BE["后端引擎（FastAPI + SQLAlchemy Async）"]
        B1["双阶段任务编排器<br/>Searcher → Extractor"]
        B2["ReAct 代理与并发工具调度<br/>多模型路由 + 自动重试"]
        B3["政策图谱提取器 &<br/>向量检索服务（RAG）"]
        B4["安全治理层<br/>JWT 轮换 · SSRF 防护 · 限流"]
    end

    subgraph TOOLS["外部数据与扩展工具层"]
        T1["多源搜索引擎<br/>Tavily / Serper / Bocha / Bing / Baidu"]
        T2["企业与政策数据源<br/>工商情报 / 政府官网 / 公众号深读"]
        T3["MCP Bridge<br/>可扩展外部 MCP 工具服务"]
    end

    subgraph STORE["数据与持久化层"]
        S1["SQLite (WAL 异步)<br/>任务 / 会话 / 证据 / 图谱 / 审计"]
        S2["向量分块与本地技能仓<br/>skills/*.md · templates/"]
    end

    FE <-->|"REST / SSE Stream"| BE
    BE <--> TOOLS
    BE <--> STORE
```

---

## 核心界面展示

<table>
  <tr>
    <td width="50%" align="center">
      <img src="./demo/screenshots/01-home-research-studio.png" alt="AI 深度研究与知识地图生成工作台" width="100%" /><br/>
      <b>01 · AI 深度研究与知识地图工作台</b><br/>
      <sub>覆盖知识地图、概念方案、实施方案、企业调查、合同审查 5 大 Agent 模式</sub>
    </td>
    <td width="50%" align="center">
      <img src="./demo/screenshots/02-panorama-knowledge-map.png" alt="交互式全景知识地图视图" width="100%" /><br/>
      <b>02 · 交互式全景知识地图与数字员工体系</b><br/>
      <sub>自动拆解多层级业务模块与痛点解决方案，支持一键分享与 PDF 导出</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="./demo/screenshots/03-deep-research-report.png" alt="双阶段深度产业研究报告" width="100%" /><br/>
      <b>03 · 双阶段深度产业研究报告</b><br/>
      <sub>量化指标卡片、核心能力矩阵与内嵌交互式知识关系图谱</sub>
    </td>
    <td width="50%" align="center">
      <img src="./demo/screenshots/04-enterprise-due-diligence.png" alt="六维企业全景尽调报告" width="100%" /><br/>
      <b>04 · 六维企业全景尽调报告与可信度审计</b><br/>
      <sub>工商/股权/团队/知产/风险/舆情六维核查，自动输出风险标签与可信度声明</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="./demo/screenshots/05-policy-knowledge-graph.png" alt="WebGL 政策知识图谱" width="100%" /><br/>
      <b>05 · WebGL 政策知识图谱（Sigma.js）</b><br/>
      <sub>580+ 节点与脉络关系实时力导向渲染、省市年份多级筛选与社区聚类</sub>
    </td>
    <td width="50%" align="center">
      <img src="./demo/screenshots/06-react-agent-chat.png" alt="ReAct 多工具并行智能研究对话" width="100%" /><br/>
      <b>06 · ReAct 多工具并行智能研究对话</b><br/>
      <sub>完整展示思考过程、多工具并发调用统计与政府原文溯源汇总</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="./demo/screenshots/07-private-rag-kb.png" alt="私有知识库 RAG 管理" width="100%" /><br/>
      <b>07 · 私有知识库 RAG 与文档向量化</b><br/>
      <sub>支持 PDF/Word/Excel 批量上传、1024 维语义分块与对话上下文自动检索</sub>
    </td>
    <td width="50%" align="center">
      <img src="./demo/screenshots/08-skills-orchestration-hub.png" alt="热加载 Markdown AI 技能中心" width="100%" /><br/>
      <b>08 · 热加载 Markdown AI 技能编排中心</b><br/>
      <sub>10+ 内置专家级工作流技能，支持在线查阅参考资料、编辑与一键试运行</sub>
    </td>
  </tr>
</table>

---

## 目录结构

```text
knowledge-map-agent/
├── backend/                  # FastAPI + SQLAlchemy Async 后端服务
│   ├── app/                  # 路由、双阶段编排器、ReAct 引擎、工具集与 RAG 服务
│   ├── alembic/              # 数据库迁移脚本
│   ├── run.py                # Uvicorn 启动入口（默认 :8091）
│   ├── mcp_server.py         # MCP 协议服务端扩展
│   └── .env.example          # 环境变量配置模板
├── frontend/                 # React 18 + Vite 5 + Sigma.js 前端 SPA
│   ├── src/pages/            # 首页、全景图/研报、政策图谱、对话、知识库、技能中心
│   └── vite.config.js        # Vite 构建与 /api 代理配置
├── skills/                   # 热加载 Markdown 技能包（SKILL.md + references/）
├── templates/                # 报告与全景图 HTML 模板
├── deploy/                   # Nginx / Docker Compose 部署参考配置
├── docs/                     # 架构说明与工程文档
└── demo/                     # 封面图、1080p 演示视频与核心界面截图
```

---

## 快速开始

### 1. 配置并启动后端（Python 3.11+）

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# 在 .env 中填入你的 LLM API Key、搜索引擎 Key（Tavily/Serper 等）与初始管理员密码
python run.py
```

后端默认监听 `http://127.0.0.1:8091`，启动时自动初始化 SQLite 表结构并挂载 `frontend/dist/`。

### 2. 构建或开发运行前端（Node.js 18+）

```bash
cd frontend
npm install

# 生产构建（构建至 frontend/dist，由 FastAPI 直接挂载访问 http://127.0.0.1:8091/dist/）
npm run build

# 或启动 Vite 热重载开发服务（访问 http://127.0.0.1:5173，自动代理 /api → :8091）
npm run dev
```

---

## License

本项目采用 [MIT License](./LICENSE) 开源许可协议。
