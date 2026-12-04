# 输入协议与页对象标准

## 概览
本文档定义PPT排版引擎的JSON输入协议。基于8层架构模型，智能体负责L1-L4（输入标准化、模式识别、内容分析、页型判断），脚本负责L5-L7（组件选择、版式匹配、风格渲染）。

## 顶层结构

```json
{
  "deck": { ... },
  "pages": [ ... ]
}
```

### deck对象（全局设定）

| 字段 | 类型 | 必需 | 说明 |
|------|------|------|------|
| `title` | string | 是 | 课程/汇报标题 |
| `author` | string | 否 | 作者/主讲人 |
| `scene` | string | 是 | 场景模式：`proposal_mode` 或 `courseware_mode` |
| `style` | string | 是 | 视觉风格：`black_gold` / `minimal_white` / `teaching_clear` |

scene与style的推荐搭配：
- `proposal_mode` + `black_gold`：高端商务汇报
- `proposal_mode` + `minimal_white`：通用商务/技术说明
- `courseware_mode` + `teaching_clear`：教学课件

### pages数组（页级对象）

每个page对象包含以下字段：

| 字段 | 类型 | 必需 | 说明 |
|------|------|------|------|
| `page_id` | string | 否 | 页面唯一标识（如 p01, p02） |
| `page_type_hint` | string | 是 | 页型：见下方页型列表 |
| `title` | string | 视页型 | 主标题 |
| `subtitle` | string | 否 | 副标题 |
| `content` | object | 是 | 页面内容，结构因页型而异 |

## 页型列表与content结构

### 通用页型

| page_type_hint | 名称 | 适用场景 | content结构 |
|------|------|------|------|
| `cover` | 封面页 | 课程/汇报首页 | `{author, golden_sentence}` |
| `toc` | 目录页 | 章节列表 | `{bullets: [string]}` |
| `chapter` | 章节过渡页 | 模块分隔 | `{golden_sentence}` |
| `single_point` | 单观点强调 | 核心观点展示 | `{description, golden_sentence}` |
| `three_points` | 三要点 | 3个并列要点 | `{bullets: [string], golden_sentence}` |
| `four_points` | 四要点 | 4个并列要点 | `{bullets: [string], golden_sentence}` |
| `comparison` | 对比页 | 左右对比 | `{left: {title, items}, right: {title, items}, golden_sentence}` |
| `process` | 流程/步骤 | 步骤展示 | `{bullets: [string], golden_sentence}` bullets建议"步骤名：描述"格式 |
| `data_highlight` | 数据强调 | 关键数据展示 | `{data: [{number, unit, label}], golden_sentence}` |
| `quote` | 金句页 | 总结性金句 | `{golden_sentence, attribution}` |
| `summary` | 总结页 | 课程/汇报总结 | `{bullets: [string], golden_sentence}` |
| `closing` | 封底 | 结束页 | `{}` |

### 各页型content详细说明

**cover**：
```json
{
  "page_type_hint": "cover",
  "title": "主标题",
  "subtitle": "副标题",
  "content": {
    "author": "主讲人",
    "golden_sentence": ""
  }
}
```

**three_points / four_points / summary**：
```json
{
  "page_type_hint": "three_points",
  "title": "核心观点",
  "subtitle": "支撑说明",
  "content": {
    "bullets": [
      "要点1：详细说明",
      "要点2：详细说明",
      "要点3：详细说明"
    ],
    "golden_sentence": "金句内容"
  }
}
```

**comparison**：
```json
{
  "page_type_hint": "comparison",
  "title": "对比分析",
  "content": {
    "left": {
      "title": "方案A",
      "items": ["特点1", "特点2", "特点3"]
    },
    "right": {
      "title": "方案B",
      "items": ["特点1", "特点2", "特点3"]
    },
    "golden_sentence": "对比金句"
  }
}
```

**process**：
```json
{
  "page_type_hint": "process",
  "title": "执行步骤",
  "content": {
    "bullets": [
      "步骤名1：步骤描述内容",
      "步骤名2：步骤描述内容",
      "步骤名3：步骤描述内容"
    ],
    "golden_sentence": "流程金句"
  }
}
```

**data_highlight**：
```json
{
  "page_type_hint": "data_highlight",
  "title": "核心数据",
  "content": {
    "data": [
      {"number": "98%", "unit": "准确率", "label": "模型准确率"},
      {"number": "3.2x", "unit": "效率提升", "label": "处理速度"},
      {"number": "50+", "unit": "场景", "label": "应用场景"}
    ],
    "golden_sentence": "数据金句"
  }
}
```

**definition**：
```json
{
  "page_type_hint": "definition",
  "title": "核心概念",
  "content": {
    "term": "术语名称",
    "definition": "术语的详细定义和解释",
    "notes": ["补充说明1", "补充说明2"],
    "golden_sentence": "概念金句"
  }
}
```

**quote**：
```json
{
  "page_type_hint": "quote",
  "title": "",
  "content": {
    "golden_sentence": "金句内容",
    "attribution": "出处"
  }
}
```

## 约束规则

| 页型 | 标题上限 | 要点上限 | 降级目标 |
|------|----------|----------|----------|
| cover | 30字 | 0 | - |
| chapter | 20字 | 0 | - |
| single_point | 30字 | 0 | - |
| three_points | 20字 | 5 | single_point |
| four_points | 20字 | 5 | three_points |
| comparison | 20字 | 每侧5 | single_point |
| process | 20字 | 5 | three_points |
| data_highlight | 20字 | 4个数据 | three_points |
| quote | - | 0 | - |
| summary | 20字 | 5 | - |

脚本会在运行时自动检查约束，超限时降级到兼容页型。

## 调用方式

```bash
# 生成全部页面
python3 scripts/generate_pptx.py --input design.json --output output.pptx

# 仅生成第3页
python3 scripts/generate_pptx.py --input design.json --output output.pptx --page 3

# 生成第1-5页
python3 scripts/generate_pptx.py --input design.json --output output.pptx --start 1 --end 5
```

## 常见错误

1. **scene缺失**：必须指定 `proposal_mode` 或 `courseware_mode`
2. **style无效**：必须是 `black_gold` / `minimal_white` / `teaching_clear` 之一
3. **page_type_hint无效**：必须是页型列表中的值
4. **bullets格式错误**：必须是字符串数组，不能是单个字符串
5. **comparison缺少left/right**：对比页必须包含左右两侧数据
6. **data_highlight缺少data**：数据页必须包含data数组
