# v0.3.0 — 可迁移的记忆路由

本版把「换机 / 换目录后记忆入口失效」作为一等问题处理。数据库 schema 未变，
旧 `memory.db` 和 `raw_data/` 可以直接沿用。

## Added

- `--project_path auto`：从 cwd 向上查找 `memory.db`，只接受 `memory.db`；
  找不到，或只找到 `.git` / `.mcp.json` 但同目录没有 `memory.db` 时失败关闭，
  不创建空库。
- `agent-projects doctor`：只读体检项目根、`memory.db`、
  `PRAGMA integrity_check`、每条记录的原文路径、`.mcp.json` 入口和全局索引；
  支持 `--json`，退出码非零表示有问题。
- `agent-projects repair`：默认 dry-run；`--apply` 才写入。可把可解析的绝对
  `file_path` 改成 `raw_data/<id>/raw.txt`，重写 `.mcp.json` 入口，清理
  0 字节 sidecar；`--root <目录>` 按项目名重新定位迁移后的全局索引条目。
- `agent-projects mcp-entry [path]` / `mcp-entry --all`：把项目入口切换到
  用户级 venv 的 `agent-memory-mcp.exe` + `--project_path auto`。

## Changed

- 新写入的 `file_path` 存相对项目根的 POSIX 路径：
  `raw_data/<id>/raw.txt`。
- 读取按以下顺序解析，且不允许读取 `RAW_DIR` 之外的文件：
  1. 相对路径 → 当前 `ROOT`；
  2. 绝对路径 → 必须在当前 `RAW_DIR` 内；
  3. 回退到 `raw_data/<id>/raw.txt`；
  4. 仍不存在则报错并列出尝试过的路径。
- `update_entity()` 重写正文时同步刷新 `file_path`。

## Compatibility

- 旧记录里的绝对路径无需迁移即可读取；`repair --apply` 可批量相对化。
- SQLite schema 不变；`memory.db` / `raw_data/` 可直接复制到新目录。
- `doctor` 对旧路径记录显示 `absolute` / `fallback`，迁移后可一键改成
  `relative`。

## Verification

```text
python -m pytest tests -q
85 passed
```

迁移后的推荐步骤：

```powershell
py -3.12 -m venv %USERPROFILE%\.agent-memory-router\venv
%USERPROFILE%\.agent-memory-router\venv\Scripts\python -m pip install -e <router>
python <router>\projects_cli.py repair --all --root <新根目录> --apply
python <router>\projects_cli.py doctor
```
