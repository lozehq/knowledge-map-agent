# Skills 目录约定

本目录维护"新视界Agent"加载的所有技能(skill). 每个技能有两种存在形式:

## 1. 目录形式 (运行时使用)

`skills/<skill_id>/` 是后端运行时**实际加载**的形式. 必须包含:

```
skills/<skill_id>/
├── SKILL.md           # 必须. 含 frontmatter (name/description) + 主提示词
├── references/        # 可选. 参考资料文件; SKILL.md 可用 inline_references
│                       #   控制是否预加载(节省 ~50-90% prompt token).
├── assets/            # 可选. 图片/数据文件
└── scripts/           # 可选. 辅助脚本(用户如需可执行)
```

后端 `backend/app/services/skill_loader.py` 通过 mtime-based 缓存读取这些目录,
编辑 SKILL.md 后下次请求自动失效, 无需重启 PM2.

**安全约束** (P0 fix per 2026-04 audit, 见 skill_loader.py 第 10-22 行):
`<skill_id>` 必须匹配 `^[a-zA-Z0-9_-]{1,80}$`, 防 path traversal.

## 2. 归档形式 (`*.skill.zip`)

`skills/<skill_id>.skill.zip` 是**分发用的 ZIP 归档**, 内容等同对应的目录.
代码不引用这些文件, 它们仅用于:

- 把 skill 完整打包发给团队成员
- 跨环境同步 (本地 → 服务器, 或不同部署之间)
- 版本归档备份

### 命名约定历史

P2 (2026-04) 之前后缀是 `.skill` (如 `ai-knowledge-decomposition.skill`),
Windows 不识别该后缀 → 双击不能直接预览内容. 改后缀为 `.skill.zip`:

- ✅ Windows 双击进 ZIP 浏览器, 可以直接看 SKILL.md
- ✅ macOS / Linux 用 `unzip` 同理
- ✅ 仍保留语义 (`.skill.zip` 一眼识别"是 zip 形式的 skill")

### 怎么生成

```bash
cd skills
zip -r ai-knowledge-decomposition.skill.zip ai-knowledge-decomposition/
# 或反过来解压
unzip ai-knowledge-decomposition.skill.zip
```

## 当前 9 个内置技能

| skill_id | 用途 |
|---|---|
| ai-knowledge-decomposition | AI 知识拆解 |
| business-methodology | 业务方法论 |
| course-design-coach | 课程设计教练 |
| fabe-converter | FABE 销售话术转换 |
| fy-speech-generator | 飞越演讲稿生成 |
| knowledge-extractor | 知识抽取 |
| policy-collector | 政策采集 |
| ppt-content-crafter | PPT 内容创作 |
| ppt-course-designer | PPT 课程设计 |

每个技能在 `skills/<id>/SKILL.md` 顶部 frontmatter 声明 `name:` (中文显示名),
前端 SkillSelect 下拉读这个字段.
