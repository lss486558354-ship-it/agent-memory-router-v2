# 项目索引：Agent Memory Router

> 最后更新：2026-11-15（v2/v3 交叉链接 + GitHub Topics）
> 本文件供 Agent 快速建立全局认知。**不需要读它以外的文件就能知道项目长什么样**，
> 具体实现再按需查看对应源码。

## 一、基本信息

| 项 | 值 |
|---|---|
| 定位 | 项目级自治 + 用户级索引的 Agent 本地长期记忆路由系统 |
| 版本 | 0.2.0 |
| 语言 | Python 3.10+ |
| 运行时依赖 | `mcp>=2.0`（唯一） |
| 开发依赖 | `pytest>=8.0`、`ruff>=0.6` |
| 存储 | 每个项目一个 SQLite（标准库 `sqlite3`）+ 本地原文文件 |
| 入口 | `projects_cli.py`（agent-projects）、`register_project.py`、`init_db.py`、`cli.py`、`mcp_server.py` |
| 测试 | 47 个用例（core 32 + registry 7 + scaffold 8） |
| License | MIT |
| 项目数据 | `<项目根>/memory.db`、`<项目根>/raw_data/<id>/raw.txt` |
| 全局索引 | `~/.agent-workflow/projects_index.json`（仅路径，不含记忆） |
| 远端 | https://github.com/lss486558354-ship-it/agent-memory-router-v2 |

## 二、核心设计

两句话：

1. **记忆按项目自治**：每个项目自己的数据库，路径由项目根解析。
2. **索引只登记项目**：全局 JSON 只记「本机有哪些记忆工作区」，不存内容。

```
项目 .mcp.json --project_path → MCP Server 进程 → <项目>/memory.db + raw_data/
                                                        ↑
                                          agent-projects list → ~/.agent-workflow/projects_index.json
```

核心价值仍是「先搜摘要，再按 ID 取原文」。任何改动如果让 Agent 能"顺手批量读原文"，
都等于破坏设计初衷。

## 三、目录结构与职责

| 文件 | 职责 | 不要在这里做什么 |
|---|---|---|
| `memory_core.py` | 唯一的 schema、连接、CRUD、项目根解析（`configure`）、旧库迁移 | —— |
| `mcp_server.py` | MCP 工具定义、参数校验、JSON 包装、`--project_path` | 不要写 SQL |
| `cli.py` | argparse 子命令、表格输出、`--project_path` | 不要写 SQL |
| `init_db.py` | 初始化指定项目的库 | 不要写业务逻辑 |
| `project_registry.py` | 全局索引的唯一读写实现、原子写、去重、路由路径解析 | 不要在这里碰记忆库 |
| `register_project.py` | 只登记项目，不生成文件 | 不要重复实现 JSON 写入 |
| `projects_cli.py` | `agent-projects init/list/register/unregister/where`、脚手架 | 不要重复实现注册逻辑 |
| `templates/` | `.cursorrules` 与 memory-manager Skill 模板（随 wheel 分发） | —— |
| `CLAUDE.md` / `.cursorrules` | Agent 行为约束（四条铁律 + 项目边界） | —— |
| `.claude/skills/memory-manager/SKILL.md` | 读写 SOP、反模式、项目边界 | —— |
| `docs/GOAL.md` | 需求原点、五模块验收标准、明确不做的事 | —— |
| `tests/` | 行为测试 + 安全测试 + 隔离测试 | —— |

## 四、数据流

**项目根解析**（`memory_core.configure`）：

```
configure(project_path) → MEMORY_ROUTER_HOME → os.getcwd()
  → ROOT / DATA_DIR（兼容旧引用）
  → RAW_DIR = ROOT/raw_data
  → DB_PATH = ROOT/memory.db
  → LEGACY_DB_PATH = ROOT/data/memory.db
```

**初始化 / 迁移**（`init_db`）：

```
ROOT.mkdir + RAW_DIR.mkdir
  → 若 DB_PATH 不存在且 LEGACY_DB_PATH 存在：SQLite backup 复制，保留旧库
  → 建两张表
  → 返回 project_path/db_path/raw_dir/tables (+ migrated_from)
```

**写入**（`add_entity`）：

```
校验 title/content
  → 取下一个 ID（按前缀查最大序号，Python 内解析）
  → 原文写 raw_data/<id>/raw.txt.tmp，再 rename
  → INSERT INTO entities
  → 可选 INSERT INTO relations
  → 失败则删除刚写的原文和空目录
  → 返回 get_entity(id)
```

**检索**（`search_memory`）：

```
LIKE 转义 → 拼 WHERE（keyword 匹配 title/keywords/id，可选 type）
  → ORDER BY 标题命中优先, created_at DESC
  → LIMIT 夹在 1..50
  → 只返回 entities 表字段（不含原文）
```

**脚手架**（`projects_cli.scaffold_project`）：

```
校验项目目录
  → .mcp.json：合并 mcpServers，agent-memory-router 带 --project_path
  → .cursorrules / .gitignore：只替换/追加受管标记块，写前备份
  → skill：已存在默认跳过，--force 才覆盖并备份
  → memory_core.configure + init_db（可能迁移旧库）
  → register_project 写全局索引
```

**全局索引**（`project_registry`）：

```
read_index：不存在→空；JSON 损坏→ProjectRegistryError（不静默清空）
register_project：normcase(resolve) 去重；保留 registered_at；更新 last_seen
write_index：同目录 .tmp → replace 原子写
```

## 五、关键常量与约定

| 名称 | 值 | 说明 |
|---|---|---|
| `MAX_RAW_BYTES` | 2 MiB | 超过则拒绝整篇加载 |
| `MAX_SEARCH_LIMIT` | 50 | 单次检索硬上限 |
| `DEFAULT_SEARCH_LIMIT` | 10 | 默认返回条数 |
| `_RECORD_ID_RE` | `^[A-Za-z][A-Za-z0-9_]{0,63}$` | 安全白名单 |
| `TYPE_PREFIXES` | decision→D, code_change→C, issue→I, note→N, session→S, reference→R | 未知类型用 M |
| `MEMORY_ROUTER_HOME` | 环境变量 | 项目根的第二优先级，测试/隔离用 |
| `AGENT_WORKFLOW_HOME` | 环境变量 | 覆盖 `~/.agent-workflow` |
| `AGENT_MEMORY_ROUTER_PATH` | 环境变量 | 覆盖路由器目录 |
| `INDEX_VERSION` | 1 | 全局索引 schema 版本 |
| `MANAGED_START/END` | `# >>> agent-workflow:managed >>>` / `# <<< ... <<<` | 只改块内内容 |

## 六、用户需求推断

- 目标是**简历项目**：独立开发、MCP、Agent 记忆路由 —— README 要把设计取舍讲透，
  而不只是罗列 API。
- 用户要"极轻量"：不引入向量库、ORM、Web 框架，只依赖 MCP SDK。
- v0.2 明确要求「用户级索引 + 项目级自治」：拒绝常驻全局服务；
  每个项目独立 `.mcp.json` / `.cursorrules` / skill / DB。
- 用户强调「在任意项目根目录运行注册脚本」和「一条命令看本机哪些项目有记忆」，
  说明他同时管理多个工作区，且不希望记忆串味。
- 用户要求旧数据不能丢：迁移采用复制并保留旧库。
- 需要开源到 GitHub（public），所以不能把本地数据、密钥带进仓库。

## 七、编码习惯（本仓库体现的）

- 中文注释，解释**为什么**而不是**做了什么**
- 类型注解 + `from __future__ import annotations`
- 错误用自定义异常层级（`MemoryRouterError`、`ProjectRegistryError`、`ScaffoldError`）
- CLI 与 MCP 的错误统一转成用户可读提示
- 入口函数签名 `main(argv: list[str] | None = None) -> int`，便于测试
- 常量集中在模块顶部并带注释
- 写用户文件前备份；危险覆盖必须显式 `--force`

## 八、修改历史

| 日期 | 变更 |
|---|---|
| 2026-10-24 | 初始实现：`memory_core.py`、`init_db.py`、`cli.py`、`mcp_server.py` |
| 2026-10-24 | 加入 29 个离线测试（含目录穿越、LIKE 转义、大小上限） |
| 2026-10-24 | 加入 `CLAUDE.md`、`.cursorrules`、`memory-manager` Skill |
| 2026-10-24 | 加入 README、LICENSE、pyproject、gitignore，准备开源 |
| 2026-10-24 | 加入 `docs/GOAL.md`，固化原始需求与验收标准 |
| 2026-10-25 | v0.2：项目根解析 `configure()`，数据改为 `<项目>/memory.db` + `raw_data/` |
| 2026-10-25 | v0.2：`mcp_server.py` / `cli.py` / `init_db.py` 支持 `--project_path` |
| 2026-10-25 | v0.2：新增 `project_registry.py`、`register_project.py`、`projects_cli.py` 与模板 |
| 2026-10-25 | v0.2：旧 `data/memory.db` 自动复制迁移并保留旧库 |
| 2026-10-25 | v0.2：测试增至 47 个（项目隔离、注册表、脚手架） |
| 2026-10-25 | v0.2：更新 README / CLAUDE.md / .cursorrules / Skill / 本索引 |
| 2026-11-15 | 增加与 Agent-LongRun-Framework-v3 的交叉链接；补 GitHub Topics（MCP 发现性） |

## 九、技术债务

| 项 | 影响 | 建议 |
|---|---|---|
| 无中文分词 | 搜「上下文膨胀」搜不到「上下文溢出」 | 依赖 keywords 多写同义词；后续可接 jieba 或 FTS5 |
| 无删除命令 | 误写入的记录只能手工改 SQLite | 若加，必须做成软删除 + 二次确认 |
| `update_entity` 覆盖写原文 | 旧版本不可追溯 | 需要留痕时新建记录 + `supersedes` 关系 |
| 单连接串行 | 同项目高并发写入会等锁 | 当前单机单用户场景够用 |
| 同进程项目根是模块全局 | 同一进程内不能安全并发操作多个项目 | 生产使用走多个 MCP 子进程；或在未来改成 context 对象 |
| 全局索引不跨机同步 | 换机器要重新 register | 如需同步，另行导出 JSON，不放进项目库 |
| 未自动生成 `.cursor/mcp.json` | Cursor 用户需手工复制 | 可加 `--cursor` 选项，但要先确认目录约定 |
| 无 MCP 集成测试 | 只验证了工具函数与 `--check` | 可加 `mcp` 客户端端到端测试 |

## 十、Agent 自检清单

开始工作前：

1. 需要历史信息 → `search_memory`，不要翻文件
2. 确认当前项目边界：只读写本项目 `memory.db`
3. 需要改存储逻辑 → 只改 `memory_core.py`，其它入口不复制 SQL
4. 需要改全局索引 → 只改 `project_registry.py`
5. 改了 `_RECORD_ID_RE` 或路径拼接 → 必须重跑目录穿越测试
6. 改了脚手架 → 必须验证「保留用户配置」与「备份」测试
7. 完成非平凡修改 → `save_memory` 写一条 `code_change`
8. 提交前 → `python -m pytest tests/ -q` 全绿
