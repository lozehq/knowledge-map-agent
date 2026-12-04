# 设计系统规范 v4 - 顶流对标版

## 概览
本文档定义PPT排版引擎v4的Design Tokens、风格库和组件库。基于顶流设计案例（Apple发布会、Stanford课件、Linear等）进行优化，核心改进：**超大字号道具化、横向时间线、卡片化目录、渐变背景**。

## 一、Design Tokens体系 v4

### 核心改进

| 改进项 | v3 | v4 | 顶流对标 |
|--------|----|----|---------|
| 封面标题 | 56pt | 72pt | Apple发布会 |
| 章节号 | 无 | 100pt（半透明背景） | Apple发布会 |
| 核心词 | 无 | 64pt | Apple发布会 |
| 要点序号 | 60pt | 64pt（半透明背景） | Apple发布会 |
| 数据数字 | 60pt | 150pt | Apple发布会 |
| 目录 | 编号列表 | 卡片网格(3x2) | Stanford课件 |
| 流程 | 垂直卡片 | 横向时间线 | Linear/现代流程 |
| 背景 | 纯色 | 渐变背景 | 现代设计 |

### Token类别

| 类别 | 示例 | 作用 |
|------|------|------|
| 渐变背景色(bg_start/bg_end) | #0A0A0A → #1A1A1A | 封面/章节/金句/封底 |
| 浅色背景(bg_light) | #F8FAFC | 正文页背景 |
| 卡片背景(bg_card) | #1C1C1C | 内容卡片 |
| 文字层级(text_primary/secondary) | #FFFFFF / #A0A0A0 | 标题/正文/辅助 |
| 强调色(accent_gold/accent_blue) | #C9A96E / #4F46E5 | 金色/蓝色强调 |
| 道具化字号(point_num/data_num) | 64pt / 150pt | 超大数字背景 |

### 三种风格Token

#### 1. 交付型黑金 (black_gold)

**顶流对标**：McKinsey专业咨询报告

**设计特征**：
- 深色渐变背景 (#0A0A0A → #1A1A1A)
- 金色强调 (#C9A96E / #E8D5A3)
- 超大字号道具化处理

**Token定义**：
```python
color:
  bg_start: #0A0A0A
  bg_end: #1A1A1A
  bg_light: #141414
  bg_card: #1C1C1C
  text_primary: #FFFFFF
  text_secondary: #A0A0A0
  accent_gold: #C9A96E
  accent_light: #E8D5A3
  divider: #2A2A2A

font_spec:
  cover_title: 72pt
  chapter_num: 100pt
  core_word: 64pt
  point_num: 64pt
  data_num: 150pt
  title_h1: 48pt
  title_h2: 36pt
  title_h3: 24pt
  body_base: 16pt
  body_small: 13pt

spacing:
  mx: 0.8"  # 边距
  mt: 0.6"  # 标题顶部偏移
  gap: 0.4"  # 元素间距
  card_gap: 0.5"  # 卡片间距
```

**装饰元素**：
- 封面/章节/金句/封底：大号装饰圆（半透明金色）
- 装饰线：金色细线

#### 2. 极简商务白 (minimal_white)

**顶流对标**：Apple Keynote

**设计特征**：
- 浅色渐变背景 (#F8FAFC → #E2E8F0)
- 靛蓝色强调 (#4F46E5 / #818CF8)
- 大面积留白，超大字号

**Token定义**：
```python
color:
  bg_start: #F8FAFC
  bg_end: #E2E8F0
  bg_light: #FFFFFF
  bg_card: #FFFFFF
  text_primary: #1E293B
  text_secondary: #64748B
  accent_blue: #4F46E5
  accent_light: #818CF8
  divider: #E2E8F0

font_spec:
  cover_title: 72pt
  chapter_num: 100pt
  core_word: 64pt
  point_num: 64pt
  data_num: 150pt
  title_h1: 48pt
  title_h2: 36pt
  title_h3: 24pt
  body_base: 16pt
  body_small: 13pt

spacing:
  mx: 1.0"  # 更大边距，营造留白
  mt: 0.8"
  gap: 0.5"
  card_gap: 0.6"
```

**装饰元素**：无（极简风格）

#### 3. 教学清晰风 (teaching_clear)

**顶流对标**：Stanford课件

**设计特征**：
- 浅色渐变背景 (#F0F7FF → #E1F0FF)
- 教学蓝 (#2B6CB0 / #63B3ED)
- 红/橙/绿步骤色，增强步骤识别

**Token定义**：
```python
color:
  bg_start: #F0F7FF
  bg_end: #E1F0FF
  bg_light: #FFFFFF
  bg_card: #FFFFFF
  text_primary: #1A1A2E
  text_secondary: #4A5568
  accent_blue: #2B6CB0
  accent_light: #63B3ED
  divider: #BEE3F8
  step_red: #E53E3E
  step_orange: #DD6B20
  step_green: #38A169

font_spec:
  cover_title: 72pt
  chapter_num: 100pt
  core_word: 64pt
  point_num: 64pt
  data_num: 150pt
  title_h1: 48pt
  title_h2: 36pt
  title_h3: 24pt
  body_base: 18pt  # 课件模式字号更大
  body_small: 14pt

spacing:
  mx: 0.8"
  mt: 0.6"
  gap: 0.4"
  card_gap: 0.5"
```

**装饰元素**：无

## 二、组件库 v4

### 通用组件

| 组件 | 功能 | 特点 |
|------|------|------|
| comp_page_num | 页码 | 右下角，小字号 |
| comp_title_block | 标题区 | 主标题+副标题 |
| comp_golden | 金句 | 居中斜体带引号 |
| comp_decor_circle | 装饰圆 | 大号半透明圆（黑金专用） |

### 核心内容组件（顶流对标）

#### comp_proposed_number_cards - 道具化编号卡片

**顶流对标**：Apple发布会

**设计特征**：
- 超大数字背景（64pt，半透明）
- 数字居中显示在圆形背景上
- 标题（28pt）+ 描述（16pt）叠加在数字上方

**参数**：
- bullets：要点列表（建议用"标题：描述"格式）

**输出**：
- 横向排列的道具化数字卡片

#### comp_timeline - 横向时间线

**顶流对标**：Linear/现代流程设计

**设计特征**：
- 横向大号圆点（0.8"直径）
- 步骤号（24pt）居中显示在圆点内
- 时间线连接线
- 步骤名（24pt）+ 描述（14pt）居中显示

**参数**：
- steps：步骤列表（建议用"步骤名：描述"格式）

**输出**：
- 横向时间线布局，最多5个步骤

#### comp_comparison_enhanced - 增强对比

**顶流对标**：现代对比设计

**设计特征**：
- 左右区域使用不同背景色（浅色/深色）
- 大号对比标题（32pt）
- 中心大号VS圆圈（0.6"直径）

**参数**：
- lt：左侧标题
- li：左侧列表
- rt：右侧标题
- ri：右侧列表

**输出**：
- 左右对比布局，VS居中

#### comp_definition_enhanced - 增强定义框

**顶流对标**：Stanford课件

**设计特征**：
- 左侧彩色边框（0.15"宽）
- 术语超大字号（28pt）
- 定义框（半透明背景）

**参数**：
- term：术语名称
- definition：术语定义

**输出**：
- 左侧边框+术语大字+定义框

#### comp_data_proposed - 超大道具化数据

**顶流对标**：Apple发布会

**设计特征**：
- 超大数字背景（120-150pt，半透明圆形）
- 数字居中显示
- 单位（24pt）+ 标签（16pt）在数字下方

**参数**：
- data_items：数据列表，每个包含number/unit/label

**输出**：
- 横向排列的道具化数据块

## 三、页型与组件映射

| 页型 | 使用的组件 | 顶流对标 |
|------|-----------|---------|
| cover | decor_circle + 超大标题 | Apple发布会 |
| chapter | decor_circle + 超大章节号 | Apple发布会 |
| toc | 标题 + 卡片网格 | Stanford课件 |
| single_point | 超大核心词 + 分行文字 | Apple发布会 |
| three/four_points | 道具化数字卡片 | Apple发布会 |
| comparison | 增强对比 | 现代对比设计 |
| process | 横向时间线 | Linear |
| definition | 增强定义框 | Stanford课件 |
| data_highlight | 超大道具化数据 | Apple发布会 |
| quote | 保持（已不错） | TED演讲 |
| summary | 道具化数字卡片 | Apple发布会 |
| closing | 装饰圆 + 超大Thank You | 现代发布会 |

## 四、字号对照表 v4

| 用途 | 黑金 | 极简白 | 教学清晰 |
|------|------|--------|----------|
| 封面标题 | 72pt | 72pt | 72pt |
| 章节号 | 100pt | 100pt | 100pt |
| 核心词 | 64pt | 64pt | 64pt |
| 要点序号 | 64pt | 64pt | 64pt |
| 数据数字 | 150pt | 150pt | 150pt |
| H1标题 | 48pt | 48pt | 48pt |
| H2标题 | 36pt | 36pt | 36pt |
| H3标题 | 24pt | 24pt | 24pt |
| 正文 | 16pt | 16pt | 18pt |
| 小字 | 13pt | 13pt | 14pt |
