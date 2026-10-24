# 项目目标与验收标准

> 记录于 2026-10-24。本文件是项目的**需求原点**，后续改动若与此冲突，先回来对齐。

## 一句话目标

不只是造一个工具，而是把「外部索引 + 按需加载」固化为 Agent 的底层运行规则（Rule）
和标准作业技能（Skill），解决长任务场景下的上下文截断、遗忘与幻觉。

## 简历定位

> 独立开发基于 MCP 的 Agent 专属记忆路由系统，通过配置自定义 Rule 与 Skill，
> 强制 Agent 采用「外部索引 + 按需加载」机制，彻底解决长任务场景下的上下文遗忘问题。

## 五个模块的验收标准

| # | 模块 | 验收标准 | 对应文件 | 状态 |
|---|---|---|---|---|
| 1 | 底层数据库 | SQLite 两张表：`entities`(id, type, title, keywords, file_path, created_at, update_version) / `relations`(source_id, target_id, relation_type)；每个项目独立，原文落 `<项目根>/raw_data/<id>/raw.txt` | `init_db.py` + `memory_core.py` | ✅ |
| 2 | MCP Server | `search_memory(keyword, type=None)` 查表返回摘要；`read_raw_data(record_id)` 按 ID 拉全文；`--project_path` 指定本项目库 | `mcp_server.py` | ✅ |
| 3 | 人机 CLI | `list` 列记录、`search` 搜关键词、`show` 看原文，复用同一套连接；支持 `--project_path` | `cli.py` | ✅ |
| 4 | 约束规则 | 禁止盲读全量上下文；历史问题必须先 `search_memory`；确认相关后再 `read_raw_data`；重大决策/代码修改必须写回 `entities`；禁止跨项目读写 | `CLAUDE.md` + `.cursorrules` | ✅ |
| 5 | 作业技能 | Markdown SOP：如何写入新记忆、如何精准检索 | `.claude/skills/memory-manager/SKILL.md` | ✅ |
| 6 | 项目工作区 | `agent-projects init` 生成 `.mcp.json` / `.cursorrules` / skill / `.gitignore`，建库并注册；`list` 查看本机已注册项目 | `projects_cli.py` + `templates/` | ✅ |
| 7 | 用户级索引 | `~/.agent-workflow/projects_index.json` 只登记路径；原子写、去重、损坏时报错；`register_project.py` 可在任意项目根运行 | `project_registry.py` + `register_project.py` | ✅ |

## 超出原始需求的补充（以及为什么）

| 补充 | 原因 |
|---|---|
| 额外两个 MCP 工具 `save_memory` / `link_memory` | 规则 4 要求 Agent 自动写回记忆，只有两个只读工具无法闭环 |
| `update_version` 自增 | 让「这条记忆被改过几次」可判断 |
| `relations` 外键 + 复合主键 | 防止悬空关系与重复边 |
| ID 白名单 + 路径归属校验 | `record_id` 来自模型输出，必须假设可被提示词注入 |
| LIKE 通配符转义 | 否则搜 `50%` 会返回全库 |
| 原文 2 MB 上限、检索 50 条上限 | 参数越界时夹住，而不是把上下文撑爆 |
| 29 个离线测试（v0.2 增至 47） | 把上述承诺固化成可回归的断言 |

## v0.2 架构调整（2026-10-25）

原始设计把索引固定在路由器仓库的 `data/memory.db`，所有项目共用。
实际多项目使用时会导致记忆串味、备份边界不清。v0.2 改为：

- **项目级自治**：每个项目根目录有独立 `memory.db` 与 `raw_data/`；
  `.mcp.json` 通过 `--project_path <绝对路径>` 启动 Server。
- **用户级索引**：`~/.agent-workflow/projects_index.json` 只记录本机项目路径；
  `agent-projects list` 统一查看，不承担存储。
- **无全局服务**：不引入常驻进程或全局数据库。
- **迁移不丢数据**：旧 `data/memory.db` 首次初始化时用 SQLite backup 复制，
  旧文件保留。

## 明确不做的事

- 不引入向量库 / embedding：本地零依赖、结果可解释优先
- 不做 Web UI：Agent 走 MCP，人走 CLI
- 不做多用户与权限系统：单机单用户
- 不提供删除命令：误删记忆的代价高于留噪声（需要时直接操作 SQLite）
- 不做常驻全局服务 / 全局记忆库：索引与数据都留在项目内
- 不自动同步全局索引到云端：每台机器各自维护

## 验收命令

```bash
# 路由器仓库自身
python -m pytest tests/ -q                  # 期望 47 passed

# 在任意项目根目录
agent-projects init                         # 生成骨架、建库、注册
agent-projects list                         # 期望看到该项目，DB/RAW 均为 yes
python mcp_server.py --check --project_path <项目根>   # 打印正确的项目与数据库

# 人用 CLI
python cli.py add --project_path <项目根> --type note --title "验收测试" --content "hello"
python cli.py search 验收 --project_path <项目根>
python cli.py show <返回的ID> --project_path <项目根>
```
