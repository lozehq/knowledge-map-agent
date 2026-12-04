# Alembic 使用指南

> 2026-05-08 Phase E1 引入. 与现有 `backend/app/database.py:_MIGRATIONS`
> 字典并存 — 老字典作为 fallback 不再加新行, 此后所有 schema 变更走 Alembic.

## 快速参考

```bash
cd backend

# 看当前 db 处于哪个 revision (生产 db 应该 = head)
.venv/Scripts/alembic.exe current

# 看完整 revision history
.venv/Scripts/alembic.exe history

# === 加新表 / 加列 / 改类型 (常见情况) ===
# 1. 在 backend/app/models/xxx.py 改 ORM model
# 2. 让 Alembic autogenerate diff:
.venv/Scripts/alembic.exe revision --autogenerate -m "add column foo to bar"
# 3. **必看**生成的 backend/alembic/versions/<hash>_xxx.py — autogenerate
#    会有遗漏 (类型修改 / 索引重命名 / SERVER_DEFAULT 等), 必须人工 review.
# 4. 在本地 dev db 跑一次:
.venv/Scripts/alembic.exe upgrade head
# 5. 跑测试 + 启动后端确认无破坏
# 6. commit revision file, push

# === 部署到生产 ===
# 部署脚本 (或 ssh 上去) 跑:
cd /opt/GSM/<path>/backend
.venv/bin/alembic upgrade head      # 实际 apply 待 apply 的 revision

# === 回滚一步 ===
.venv/Scripts/alembic.exe downgrade -1

# === 第一次部署 (新机器, db 是空的) ===
# create_all + _MIGRATIONS 已经建好 schema, 然后:
.venv/Scripts/alembic.exe stamp head    # 标记 baseline, 不实际跑 migration
# 注: 老机器的 db 是历史 _MIGRATIONS 累积出来的, 已通过 stamp baseline 标记.
```

## 设计权衡

### 为什么不一次性把 17 条 `_MIGRATIONS` 全部转成 Alembic revision?

1. **风险隔离**: 17 条 ALTER 转 17 个 revision, 任何一条有差异就会破坏生产 db.
2. **生产 db 已有 schema**: 转过来后必须先 stamp 跳过, 跟"baseline + no-op"一个意思.
3. **YAGNI**: 老 `_MIGRATIONS` 字典是幂等的 (PRAGMA table_info 检查), 持续工作.

### 为什么 baseline revision 是 no-op?

生产 db 已经存在所有表. 如果 baseline 写 `Base.metadata.create_all` 等价物,
Alembic 会尝试 CREATE TABLE 已存在表 → SQLite 报 "table already exists".
no-op + stamp head 让 Alembic 知道"db 已等同于 baseline 之后", 此后从这里继续.

### 与 _MIGRATIONS 字典的关系

```
init_db()          ← 启动期 (database.py)
  ├── create_all() ← 创建 ORM 声明的全部表 (新装时有效, 老机器 idempotent skip)
  ├── _MIGRATIONS  ← 历史 17 条 ALTER COLUMN, 老兼容路径 (新机器仍跑过)
  └── _verify_required_schema() ← 兜底校验

alembic upgrade    ← 部署期手动 (本指南)
  └── 走新增的 revision (从 baseline 之后)
```

新加列 / 新加表的**正式路径**是 Alembic. 不要再往 `_MIGRATIONS` 加行.
未来某 sprint 会把 `_MIGRATIONS` 字典 archive 掉 (条件: 所有部署机器都已经
通过 Alembic stamp 过 baseline 至少一次).

## 已知 ORM-vs-db drift

详见 `docs/alembic-baseline-drift.md`.
