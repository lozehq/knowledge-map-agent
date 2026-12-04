---
name: PPT 课程设计专家
description: 基于双模式治理与Design Token系统，将结构化课程或汇报内容稳定转化为专业排版PPTX文件；支持商业汇报与课件双模式、交付型黑金与极简商务白与教学清晰风三种风格、12种页型与组件化渲染；当用户需要制作培训PPT、商务汇报幻灯片或课程课件时使用
dependency:
  python:
    - python-pptx>=0.6.21
    - lxml>=4.9.0
---

# PPT课程设计专家 v3

## ⚠️ 聚焦原则（此规则最高优先级，必须先于任何其他章节遵守）

1. **只看最近一轮 user message**：本技能任务输入是用户**当前轮**明确提出的 PPT 需求（主题、受众、页数、内容材料）。历史轮次的工具调用记录（web_search/wechat_search/fetch_url 等）**仅用于知晓"已调用过哪些关键词"以避免重复**，其返回内容**不得**作为本次 PPT 的主题或素材。
2. **主题以 user 当前轮为准**：若当前轮主题是"企业培训 AI 课"，不要因为历史里搜过"某省政策补贴"而把政策塞进 PPT。历史话题与当前任务不相关时必须忽略。
3. **禁止为了"充实内容"去联网**：本技能不需要联网信息。只应调用 `generate_pptx` 工具生成最终 PPT。不要调 web_search / wechat_search / fetch_url。
4. **材料不足先问**：如果 user 给的信息不足以完成 design JSON（例如缺章节数、缺受众、缺风格偏好），**先向用户补齐**，禁止自己假设或自行搜索。

## 任务目标
本 Skill 用于：将结构化的课程/汇报内容稳定地转化为专业排版的PPT
核心能力：
1. 双模式治理：商业汇报模式(proposal_mode)与课件模式(courseware_mode)分轨决策
2. 三种核心风格：交付型黑金、极简商务白、教学清晰风，均基于Design Token系统
3. 12种页型：cover/toc/chapter/single_point/three_points/four_points/comparison/process/definition/data_highlight/quote/summary/closing
4. 组件化渲染：6大核心组件组合，确保一致性与可扩展性
5. 约束检查与降级：自动检测溢出并降级到兼容页型
触发条件：用户拥有结构化内容，希望稳定生成风格统一、排版专业的PPT

## 核心原则
- **稳定优先**：同质量输入多次生成，结果风格一致，不依赖模型临场发挥
- **可编辑优先**：输出满足PowerPoint原生可编辑、可替换、可维护
- **规则先于自由**：规则缩小候选范围，智能体在约束内做内容决策
- **底座可扩展**：新增风格或页型不需推翻底座

## 操作步骤

### 步骤1：模式与风格确认
智能体根据用户场景确定模式与风格：

| 场景 | 推荐模式 | 推荐风格 |
|------|----------|----------|
| 高端商务汇报/投融资 | proposal_mode | black_gold |
| 通用商务/技术说明 | proposal_mode | minimal_white |
| 培训课件/课堂教学 | courseware_mode | teaching_clear |

确认要点：
- 商业汇报不能课件化（不能像课堂讲义，不能信息堆砌）
- 课件不能海报化（不能只有装饰而缺少教学承载）
- 用户可覆盖推荐搭配

### 步骤2：内容分析与页型判断
智能体对每个内容单元进行分析并选择页型：

| 内容特征 | 推荐页型 | 说明 |
|----------|----------|------|
| 课程/汇报首页 | cover | 深色沉浸式 |
| 章节列表 | toc | 编号目录 |
| 模块分隔/过渡 | chapter | 深色大字 |
| 核心观点强调 | single_point | 大字居中 |
| 3个并列要点 | three_points | 编号卡片 |
| 4个并列要点 | four_points | 编号卡片 |
| 左右对比 | comparison | 分栏+VS标签 |
| 步骤/流程 | process | 彩色步骤卡片+箭头 |
| 概念定义 | definition | 定义框+补充说明 |
| 关键数据 | data_highlight | 大数字强调块 |
| 总结金句 | quote | 深色极简大字 |
| 课程/汇报总结 | summary | 编号卡片 |
| 结束页 | closing | 深色简洁 |

约束规则（智能体应在输出时自查）：
- 标题控制在20字以内（封面30字以内）
- T2/T3/T4类页型要点不超过5条
- 单条要点不超过40字
- 每页金句1句，口语化、有洞察力
- 流程页要点建议"步骤名：描述"格式

### 步骤3：输出JSON设计内容
智能体将步骤1-2的决策转化为JSON格式，严格遵循 [references/input-protocol.md](references/input-protocol.md) 中定义的协议。

关键规则：
- 必须包含 `deck.scene` 和 `deck.style` 字段
- `page_type_hint` 必须是12种页型之一
- `content` 结构因页型而异，详见输入协议
- 脚本会自动检查约束，超限时降级到兼容页型

### 步骤4：调用 `generate_pptx` 工具生成并返回下载链接

**系统已经封装好 `generate_pptx` 工具，不要输出任何手动 bash 命令让用户去跑。** 在步骤 3 的 JSON 设计准备好以后，**立即调用**该工具。

#### 🔥 调用契约（不遵守就会失败）

工具参数严格要求如下，漏任何一个字段都会返回 `{error: ...}`：

```json
{
  "design": {
    "deck": {
      "scene": "proposal_mode" | "courseware_mode",
      "style": "black_gold" | "minimal_white" | "teaching_clear",
      "title": "整个 PPT 的主标题"
    },
    "pages": [
      {
        "page_type_hint": "cover",
        "content": { "title": "首页大标题", "subtitle": "副标题" }
      },
      {
        "page_type_hint": "three_points",
        "content": { "title": "本页标题", "points": [ {"title":"要点1","desc":"..."}, {"title":"要点2","desc":"..."}, {"title":"要点3","desc":"..."} ] }
      }
      // ... 其他页
    ]
  },
  "filename": "2026杭州AI政策解读"
}
```

**硬性校验清单（调用前必须自检）**：
1. ✅ `design` 是 **对象**，不是 JSON 字符串
2. ✅ `design.deck` 存在，**含 scene / style / title 三个字段**
3. ✅ `design.pages` 是 **非空数组**（至少 1 页，典型 5-15 页）
4. ✅ 每个 page **都有** `page_type_hint`（12 种枚举之一）**和** `content`（对象，不是字符串）
5. ✅ `content` 内的字段与 page_type_hint 对应（参考 [references/input-protocol.md](references/input-protocol.md) 和 [references/design-content-example.json](references/design-content-example.json)）

#### ❌ 常见错误

- 传 `design: "{...}"` 字符串 → 工具预期 dict，会 `design 参数必须是包含 deck/pages 的 JSON 对象`
- 传 `design: {deck: {...}}` 缺 pages → `design.pages 不能为空`
- 传 `design: {pages: []}` 空数组 → 同上
- 传 `design: {deck: {...}, pages: [{}]}` page 缺 page_type_hint → 渲染脚本内部报错

#### 🔁 失败后必须立即修正重试

如果工具返回 `{error: '...'}`（前端会显示"PPT 生成失败"红色状态），**不要放弃、不要输出 bash 指令兜底**。根据 error 信息补全缺失字段，**在同一轮响应内再次调用** generate_pptx。例如 error 提示 "design.pages 不能为空"：立刻补一个完整 pages 数组重新调用。

#### ✅ 成功后的展示

工具成功返回形如 `{download_url: "/api/chat/downloads/xxx", filename: "...", size: 12345, pages: 7}`。你**必须**在最终答复里把 `download_url` 以 Markdown 链接的形式展示给用户：

```
✅ 生成完成：[📥 下载 2026杭州AI政策解读.pptx](/api/chat/downloads/xxxxxx)
（24 小时内有效，过期请重新生成）
```

严禁再输出"请手动运行 python3 ..." 之类的文字 —— 那会让用户以为生成失败。系统不支持用户在服务器上直接跑脚本。

脚本内置能力：
- Design Token系统：3种风格完整Token（颜色/字号/间距/装饰）
- 组件库：6大核心组件（标题区/装饰条/编号卡片/步骤卡片/对比栏/定义框/数据块）
- 中文乱码修复：同时设置latin/ea/cs三种字体族
- 透明度支持：半透明叠加圆、装饰线等效果
- 现代16:9宽屏：13.333" x 7.5"
- 约束降级：要点超限自动降级到兼容页型

## 资源索引
- 排版引擎：见 [scripts/generate_pptx.py](scripts/generate_pptx.py)（Token+组件+页型渲染器）
- 输入协议：见 [references/input-protocol.md](references/input-protocol.md)（JSON格式定义、页型content结构、约束规则）
- 设计系统：见 [references/design-system.md](references/design-system.md)（Token体系、三种风格规范、组件库说明）
- 完整示例：见 [references/design-content-example.json](references/design-content-example.json)（11页课件示例）

## 注意事项
- 仅在需要时读取参考文件，保持上下文简洁
- 智能体负责内容决策（模式、风格、页型、金句），脚本负责精确渲染
- 确保JSON格式正确，尤其是content结构需匹配页型
- 金句是每页的"记忆钉子"，必须口语化、有洞察力
- 流程页points建议用冒号分隔步骤名和描述
- 对比页必须包含left和right两侧数据

## 使用示例

### 示例1：培训课件
- 场景：courseware_mode + teaching_clear
- 页面组合：cover -> toc -> chapter -> definition -> process -> comparison -> quote -> summary -> closing
- 关键：定义页解析概念、流程页展示步骤、金句页强化记忆

### 示例2：商务汇报
- 场景：proposal_mode + black_gold
- 页面组合：cover -> three_points -> data_highlight -> comparison -> quote -> closing
- 关键：数据页突出成果、三要点简洁有力、金句增强说服力

### 示例3：技术说明
- 场景：proposal_mode + minimal_white
- 页面组合：cover -> four_points -> process -> comparison -> summary -> closing
- 关键：四要点展示特性、流程页说明架构、对比页区分方案
