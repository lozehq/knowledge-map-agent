# Alembic Baseline 时发现的 ORM-vs-db Drift

> 2026-05-08 Phase E1: `alembic revision --autogenerate -m baseline` 时
> 发现 3 个 schema 差异. 这是历史 `_SQLITE_INDEX_MIGRATIONS` 字典与 ORM model
> 声明不完全同步的产物. baseline revision (b2b72480e01c) 故意写为 no-op,
> M4 (revision ad12c7993c45) 单独评估每个 drift 的真正去向并清理.
>
> **状态: ✅ 全部 resolved by `ad12c7993c45_drift_fix_m4.py` (2026-05-08).**

## 发现的 3 个差异 + M4 决议

### Drift 1: `chat_sessions` 索引名不一致 ✅ resolved

```
[autogenerate] Detected removed index 'ix_chat_sessions_user_archived' on 'chat_sessions'
[autogenerate] Detected added   index 'ix_chat_sessions_is_archived' on '(is_archived,)'
```

- **db 现状**: 有 `ix_chat_sessions_user_archived` (复合索引: user_id + is_archived)
  ↳ 来源: `database.py:_SQLITE_INDEX_MIGRATIONS` (line 116-119)
- **ORM 声明**: `is_archived = Column(..., index=True)` 隐式生成单列索引
  `ix_chat_sessions_is_archived`
- **真实查询**: `chat.py:911` 永远 `WHERE user_id=? AND is_archived=?` —
  从没有"按 is_archived 单独过滤"的查询. 单列索引是 dead weight (复合索引
  以 user_id 为 leading column, 不能用在仅按 is_archived 的查询).
- **决议 (M4)**:
  - ORM: `is_archived` 去掉 `index=True`, 在 `__table_args__` 加
    `Index('ix_chat_sessions_user_archived', 'user_id', 'is_archived')`.
  - migration: `DROP INDEX IF EXISTS ix_chat_sessions_is_archived` (清理
    runtime db 上的冗余单列), `CREATE INDEX IF NOT EXISTS ix_chat_sessions_user_archived`
    (老 baseline db 上没有就加).

### Drift 2: `generations.status` 缺索引 ✅ resolved

```
[autogenerate] Detected added index 'ix_generations_status' on '(status,)'
```

- **db 现状**: baseline db 没有 `status` 索引; runtime db (新建的) 有 — 因为
  `Base.metadata.create_all()` 会按 ORM `index=True` 自动生成.
- **ORM 声明**: `generation.py` 上 `status = Column(..., index=True)`.
- **真实查询**: 仅在 `services/job_runner.py:199` 启动期 `mark_orphan_running_as_failed`
  扫一次 `WHERE status='running'`. 表不大 (单 user 几百条), 但启动期阻塞
  应用就绪, 还是值得索引 — 索引代价微小, ORM 已经声明, 保留.
- **决议 (M4)**: ORM 不变. migration 在老 db 上 `CREATE INDEX IF NOT EXISTS
  ix_generations_status`.

### Drift 3: `tool_result_cache` 索引名不一致 ✅ resolved

```
[autogenerate] Detected removed index 'ix_tool_result_cache_key' on 'tool_result_cache'
```

- **db 现状 (深挖后)**: `tool_result_cache` 表上同时有
  - `sqlite_autoindex_tool_result_cache_1` (UNIQUE auto-index, origin='u')
    — `UniqueConstraint('tool_name', 'args_hash', name='uq_tool_result_cache_key')` 自动生成
  - `ix_tool_result_cache_key` (UNIQUE INDEX, origin='c')
    — `database.py:_SQLITE_INDEX_MIGRATIONS` 单独又创建一遍
  - **冗余**: 同一对列上两个 unique index, 每次 INSERT 双倍写入成本.
- **ORM 声明**: 只有 `UniqueConstraint(name='uq_tool_result_cache_key')`.
- **决议 (M4)**:
  - ORM 保持不变 (UniqueConstraint 是更声明式的写法, semantic > naming).
  - `database.py:_SQLITE_INDEX_MIGRATIONS` 删除 `ix_tool_result_cache_key`
    创建条目 (line 130-134 旧).
  - migration: `DROP INDEX IF EXISTS ix_tool_result_cache_key` 清理冗余.
  - 从此 unique 约束完全由 ORM `UniqueConstraint` + SQLite 自动索引拥有.

## 验证

M4 应用后 (在 baseline db `backend/newshijie.db` 与 runtime db `newshijie.db` 都跑过):

```
$ alembic revision --autogenerate -m verify_zero_drift
# 生成的 revision 文件 upgrade()/downgrade() 都是 pass — 0 drift ✓
```

Post-M4 索引状态 (两 db 一致):
```
chat_sessions:        ix_chat_sessions_user_archived, ix_chat_sessions_user_id
generations:          ix_generations_share_token, ix_generations_status, ix_generations_user_id
tool_result_cache:    ix_tool_result_cache_tool_name, ix_tool_result_cache_tool_updated,
                      sqlite_autoindex_tool_result_cache_1
alembic_version:      ad12c7993c45 (M4 head)
```

## 历史教训 (写给后来人)

`_SQLITE_INDEX_MIGRATIONS` 这种 "在应用启动时跑额外 DDL" 的模式有两个坑:
1. **跟 ORM 静默漂移**: ORM 是 schema 真相, 但运行时 DDL 在 ORM 之外 —
   下次 `alembic revision --autogenerate` 看不到这些 DDL 的来源, 误以为是
   "db 上的 extra index".
2. **没有 idempotency 检查**: 重复创建已存在的索引/约束 (即便 IF NOT EXISTS
   救得了语句不报错) 会让维护者搞不清"哪些索引是 ORM 想要的, 哪些是 legacy".

M4 之后, **ORM `__table_args__` 是 schema 唯一真相**. `_SQLITE_INDEX_MIGRATIONS`
只用于 ALTER TABLE ADD COLUMN 这种 SQLite 不支持的 ORM-级 mutation
(及其少数补漏, 比如 `ix_chat_sessions_user_archived` 因为 ORM 之前没声明).
未来加新索引 → ORM `__table_args__` + `alembic revision --autogenerate`,
不再走 `_SQLITE_INDEX_MIGRATIONS`.
