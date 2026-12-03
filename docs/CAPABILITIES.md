# 能力边界与白名单

`agent-capabilities` 是一个独立子命令：它只读盘点本机可用的工具、Python 包、浏览器、skill 和 MCP 配置，并把“观察结果”和“授权策略”分开保存。

它不替代人类授权，也不是沙箱。

## 命令

```bash
# 初次初始化；已有观察文件时不重新探测
agent-capabilities init

# 强制重新探测；不会覆盖已有 policy
agent-capabilities init --force

# 后续刷新观察结果和报告；不会修改已有 policy
agent-capabilities refresh

# 只比较当前环境和已保存观察结果，不写文件
agent-capabilities diff

# 查看清单年龄、数量和过期状态
agent-capabilities status
agent-capabilities status --strict --max-age 14

# 查看单个能力的来源、风险和授权决定
agent-capabilities explain skill.user.example

# 根据现有观察结果重写报告，不重新探测
agent-capabilities report

# 校验 policy.json
agent-capabilities policy validate
agent-capabilities policy validate --strict
```

如果当前环境还没有重新安装本项目，可以用等价的模块入口：

```bash
python -m capabilities.cli --help
```

重新执行 `pip install -e .` 后，才会生成 `agent-capabilities` 控制台命令。

退出码：

- `0`：命令成功；`diff` 表示没有变化。
- `1`：参数、文件或探测错误。
- `2`：`diff` 发现变化；`status --strict` 发现清单过期；`policy validate --strict` 有警告。

## 数据文件

机器级：

```text
~/.agent-workflow/capabilities/observed.json   # 机器生成，环境快照
~/.agent-workflow/capabilities/policy.json     # 人维护，授权策略
~/.agent-workflow/capabilities/REPORT.md       # 人读摘要
```

项目级：

```text
<项目>/.agent-workflow/CAPABILITIES.md          # 项目视图
<项目>/.agent-workflow/.gitignore               # 不存在时写入，忽略报告
```

`AGENT_WORKFLOW_HOME` 可以覆盖机器级目录（测试或隔离环境用）。

## observed 与 policy 的区别

`observed.json` 只回答“本机现在看到了什么”：

- `status`：`available`、`missing`、`error`、`unknown`；
- `risk`：`local_read`、`local_write`、`external_read`、`external_write`、`install`、`credential`、`system`、`outbound`、`unknown`；
- `version`、`fingerprint`：用于发现版本或文件变化；
- skill 额外记录 `session_loaded: "unknown"`；目录存在不等于当前会话已加载。

`policy.json` 只回答“人类允许怎么用”：

```json
{
  "schema_version": 1,
  "defaults": {
    "local_read": "allow",
    "local_write": "ask",
    "external_read": "ask",
    "external_write": "ask",
    "install": "ask",
    "credential": "ask",
    "system": "ask",
    "outbound": "ask",
    "unknown": "ask"
  },
  "reviewed": ["cli.git", "python.pytest"],
  "rules": {
    "cli.demo": {"decision": "deny", "reason": "示例"}
  }
}
```

显式规则优先；未 review 的新 id 默认按 `ask`，其余才按风险默认值。`reviewed` 是首次初始化时的能力快照；之后新出现的 id 不在其中。`refresh` 不会自动把新能力加入 `reviewed`，也不会修改任何规则。

新能力需要明确处理时，编辑 `policy.json`，然后运行 `agent-capabilities report`（不需要重新探测）或 `refresh`（重新探测并刷新报告）。

## 探测边界

静态白名单内的探测：

- 只运行固定的版本命令，`shell=False`，有超时；
- 只读固定的 skill 根目录和项目 `.mcp.json` / `.cursor/mcp.json`；
- Python 包版本通过 `importlib.metadata` 读取，不导入包；
- Playwright 浏览器只看缓存目录，不启动浏览器；
- skill 只哈希 `SKILL.md`，不保存正文或描述；
- MCP 只读 server 名称，不保存 command、args 或 `env` 值；
- 默认不联网、不检查认证；`--network` / `--check-auth` 显式开启，`--full` 等价于两者都开启；
- 不扫描整个 home，不读取 `.env`、凭证配置或账号信息。

## 非声明

- 这不是完整的安全审计，也不证明本机安全。
- 报告中的“available”只表示探测到，不表示调用安全或已授权。
- `session_loaded` 目前只能是 `unknown`，不能用 skill 目录存在推断当前会话已经加载。
- 首版不新增 MCP 工具，不在 MCP 启动时探测，也不做后台文件监视；更新由显式命令触发。
