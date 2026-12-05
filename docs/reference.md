# 运行、工具与开发参考

[返回首页](../README.md) · [对话与异常处理](agent-chat.md) · [Mac App](mac-app.md) · [网页扩展](../extension/README.md)

## 从终端启动

需要 Python 3.9 或更高版本，主程序仅使用 Python 标准库。下载 [gemini-local-desk.pyz](https://github.com/L3theEden/gemini-local-desk/releases/latest/download/gemini-local-desk.pyz)，在下载目录打开终端，把示例路径换成自己的项目目录。

macOS 或 Linux：

```sh
python3 gemini-local-desk.pyz "/path/to/project"
```

Windows PowerShell：

```powershell
py -3 .\gemini-local-desk.pyz "C:\work\project"
```

浏览器会打开工作台。若没有自动打开，复制终端打印的完整链接到本机浏览器。保留终端窗口，结束时按 Ctrl+C。启动时可加 `--no-browser` 只打印链接，或用 `--port` 指定端口，默认自动分配。

## 命令与受信任规则

可以直接说「请提出一条命令运行这个项目的测试，等我确认」。工作台会展示完整命令、解释器、工作目录和执行时限，可确认或拒绝。运行中可以中止，结束后可以看退出码和输出。命令默认逐条审批，符合当前授权时可自动执行。较慢的测试可在提问时说明「预计耗时两分钟，请申请 120 秒」。[受信任命令](#受信任命令) · [分层 Git 自动执行](#分层-git-自动执行)

旧版 `--tasks` 启动参数已软废弃；若启动脚本仍携带 `--tasks tasks.json`，工作台会在标准错误流提示弃用，并自动将配置中的参数数组映射为本次会话的受信任命令（`source: "legacy_task"`），在「全自动」模式下由 `command` 工具直接以参数数组无 Shell 运行（不写回磁盘配置文件）。[旧版任务示例](../examples/tasks.json)

单独提交临时命令时，每条回复只放一组三行。第二行可用 `{}` 采用项目根目录与默认的 30 秒时限，第三行直接填写 Shell 命令原文。需要在前一步成功时继续执行，可在第三行用 `&&` 串联。依赖实际输出的后续命令，等回执后再发送。多个独立命令可使用 JSON 批量请求。[批量请求](#批量请求)

```text
LOCALDESK_COMMAND_V1
{"cwd":".","timeout_seconds":30}
grep -nE 'ExcelUtil\.fill' src/sample.txt
```

审批卡会显示实际工作目录、时限及完整命令。工作台会回传可识别的格式错误，例如同一条回复包含多个三行命令块，或 JSON 命令字符串漏写转义。同一轮最多自动反馈两次，之后可点击 **让 Gemini 重发命令**。修正后的命令仍按当前授权处理。

命名任务使用固定的程序和参数。临时命令使用本机系统 Shell，可使用管道、重定向和程序参数。两种命令都以启动工作台的系统用户权限运行。项目目录是命令的起始位置，命令调用的程序仍能访问该账户有权限的其他资源。

## 工具能力与限制

Mac App 和网页版共用工具协议。首次连接和重新配对时发送常用工具及按需工具的用途和规范参数。普通追问直接转发原文。Gemini 可调用 `tool_help` 查询范围、默认值和示例，空参数返回当前工具目录。`run` 仅在配置任务后出现在速查和目录中。查看说明在各模式下都可直接执行，实际操作按当前模式审批。[提示词设计](prompt-design.md)

升级后，请连接新的 Gemini 聊天，或重新配对要继续使用的聊天。这样 Gemini 会收到新版工具说明。手动传递时，请先复制并发送当前工作台的工具说明。

### 常用工具

| 工具 | 范围 |
| --- | --- |
| `context` | 读取根目录至多 32 项和一份 README 摘录（前 32 行，最多 3 KiB）。无可用 README 时，从 package.json、pyproject.toml、Cargo.toml 或 setup.cfg 中提取一份项目名称和描述。 |
| `list` | 列出指定目录的直接子项，每页最多 200 项。大目录可按 `next_offset` 取下一页，最多扫描 4,000 项。 |
| `search` | 默认用 `query` 按名称片段搜索，优先列出精确匹配。使用 `mode: "content"` 按固定文本搜索正文，返回路径、行列及摘录。使用 `mode: "glob"` 和 `glob` 按路径模式搜索。 |
| `read` | 使用 `path` 读取至多 8 MiB 的 UTF-8 普通文件。按行用 `start` 和 `limit`。按字节用 `offset_bytes`、`limit_bytes` 和 `version`。每页至多 32 KiB。长行可按返回的 `next_offset_bytes` 继续读取。批量读取使用 `files`，最多 8 项。 |
| `edit` | 使用 `path` 和 `edits` 提交 1 至 32 处同文件替换，每项包含 `old_text` 和 `new_text`。只改一处时使用单项数组。所有片段匹配同一份原文，片段缺失、重复或重叠时整组退回。确认差异后一次写入。支持使用普通换行匹配 Windows CRLF 文件，写回时保留原格式。 |
| `write` | 按项目相对路径新建或整体替换 128 KiB 以内的 UTF-8 文本文件，同时创建缺少的父目录。需要批准时显示差异，执行时复核目录和文件版本，再原子写入文件。 |
| `command` | 提出一条临时命令，可指定项目内的工作目录。默认逐条审批，「全部允许」模式下可按白名单或 Git 授权自动执行。手动请求逐条审批，运行时支持中止。默认时限 30 秒，可用 `timeout_seconds` 申请 1 至 600 秒。最多保留 32 KiB 输出末尾。 |

名称、正文和路径模式共用 `search`。每次发送一条独立请求。

| 想查的内容 | 请求示例 |
| --- | --- |
| 名称含 `WorkbookBuilder` | `{"tool":"search","args":{"query":"WorkbookBuilder"}}` |
| Python 文件中含「开始监听」的正文 | `{"tool":"search","args":{"mode":"content","query":"开始监听","glob":"*.py"}}` |
| 匹配 `src/**/*.py` 的路径 | `{"tool":"search","args":{"mode":"glob","glob":"src/**/*.py"}}` |

已知多个文件路径时，一次 `read` 即可批量读取。回执使用 `result.tool: "read"`，在 `result.files` 中按原顺序返回各项内容或错误。每项可给路径字符串或含 `path` 和分页参数的对象，按行和按字节可用于不同项。默认每项 40 行，总正文预算 32 KiB，按项均分。

```json
{"tool":"read","args":{"files":["README.md",{"path":"src/main.py","start":10,"limit":20}]}}
```

从旧版迁移时，将 `find` 的 `pattern` 改为 `search` 的 `mode: "glob"` 和 `glob`。原 `grep` 请求改用 `search` 的 `mode: "content"` 和 `query`。原 `read_many` 请求改用 `read`，保留 `files` 参数。

### 其他工具

| 工具 | 范围 |
| --- | --- |
| `tool_help` | 用 `{"tool":"tool_help","args":{}}` 查看工具目录。若想查看某一工具的参数和示例，可在 `args.tool` 填写工具名。 |
| `ask_user` | 一次提出 1 至 4 个澄清问题。每题提供 2 至 5 个选项，支持单选、多选和自定义文本，由用户核对后统一提交。 |
| `mkdir` | 在已有的父目录下新建一级空目录。用 `write` 创建文件时，缺少的父目录会一起创建。 |
| `run` | 运行一个固定参数的命名任务。配置任务后，工具目录才会列出 `run`，也可单独用 `tool_help` 查看已配置的名称。时限为 30 秒，持续读取标准输出和错误输出。日志过长时保留末尾 32 KiB、截断标记和实际退出码。 |

### 批量请求

多个互相独立的请求可以合并为一个 JSON 数组，放在一条回复里一次提交（2 至 8 项），可用 `context`、`list`、`search`、`read`、`tool_help` 和 JSON 形态的 `command`。三行格式的命令、问卷和写入请求仍单独发送；数组中的命令写为 `{"tool":"command","args":{"command":"...","cwd":".","timeout_seconds":30}}`，与单条命令走完全相同的审批和白名单规则，且一次只运行一条。

```json
[
  {"tool": "search", "args": {"query": "WorkbookBuilder"}},
  {"tool": "read", "args": {"path": "src/main.py"}},
  {"tool": "list", "args": {"path": "docs"}}
]
```

工作台按数组顺序逐项执行，全部完成后用**一条** `{"results":[...]}` 消息回传，每项形态与单独请求的 result 相同、顺序与请求一致。单项执行出错只影响该项，其余照常返回。这样一次往返就能取回多项资料，替代原来的逐条请求与逐条回传。

只读工具在「只读批准」及以上模式直接执行。批内命令复用单条命令的白名单和 Git 授权，需确认时显示「第 i/N 项」审批卡。拒绝单项后继续处理其余项。任一待审项超过五分钟，该项和后续未执行项一起过期。回执最多 32 KiB，超限时压缩正文或命令输出并标记 `batch_truncated`，保留命令退出状态。读大文件可调低 `limit`，搜索可用 `path` 缩小范围。

手动传递时请逐条粘贴请求，多文件读取可用单条 `read.files`。[批量请求与回执示例](batch-tool-requests.md)

文件工具使用项目相对路径，过滤点开头的名称、常见密钥名称、链接和特殊文件。过滤基于名称，普通文件仍可能含有敏感内容。自动连接会把工具结果发给绑定的 Gemini 聊天。若需逐字挑选回传内容，可选手动传递。

名称搜索最多扫描 65,536 项、16,384 个目录，每个目录最多扫描 4,096 项。正文搜索每次最多检查 256 份文件、读取 4 MiB，每份须为 128 KiB 以内的 UTF-8 文本。可用 `path` 和 `glob` 缩小范围。默认跳过 `node_modules`、`__pycache__`、`target`、`build`、`dist` 和 `vendor` 的内部文件。需要时可指定这些目录为起点。`next_offset` 表示还有一页，`scan_truncated` 则表示扫描未覆盖整个范围。

例如，项目配置了名为 `check` 的任务后，可以在同一聊天说「找到默认值 12 的实现，把它改成 18，运行 check，告诉我改了哪一行、检查是否通过」。模型可以先搜索、读到具体实现，提交一处可审阅的修改，再按实际命令输出汇报结果。

工作台仅监听 `127.0.0.1`。API 校验本机来源、主机地址和每次启动随机生成的令牌。文件和命令的操作预览有效期为五分钟，问答卡有效期为三十分钟。会话和审批保存在内存中，命令白名单例外，保存在本机文件并随启动载入。命令的系统权限独立于文件工具的路径检查。

## 权限与手动传递

工具权限在本次工作台进程中生效，新请求按当前配置处理。需要逐字查看要传给 Gemini 的内容时，断开自动连接并展开 **手动传递**。手动提交的临时命令仍会生成审批卡。完成后可复制结果回原聊天。

### 受信任命令

首次使用时当前项目的受信任命令为空。可在工作台添加完整字面命令、项目相对工作目录和可选展示别名（`alias`，1–40 字）。工作台还会只读扫描项目根目录的 `AGENTS.md` 验证表格、`package.json` 的 `scripts`、`pyproject.toml` 和 `Makefile` 目标，生成本机可直接运行的 **项目推荐命令**（`source: "discovered"`），一键信任即可落盘。「全自动」模式下，符合条件的审批卡也可勾选 **成功执行后记住这条命令**。

每条规则绑定当前工作区、工作目录、完整命令和登记时核实的外部可执行程序身份。自动执行仅用于「全自动」模式下已连接的聊天，时限最多 30 秒，直接调用登记程序而不经过 Shell。需要管道、重定向、变量展开等 Shell 语法的命令仍逐条审批。规则以 `0o600` 权限原子保存在 `~/.gemini-local-desk/allowlists/<工作区标识>.json`（兼容读取旧版 v1 条目）。

Gemini 在「全自动」模式下可用 `tool_help` 查询 `command`，获取当前已生效的 `trusted_commands` 与 `git_policy`。

### 分层 Git 自动执行

在信任的项目里，切换到 **全自动** 模式后可按需开启两档会话级 Git 自动执行（`/api/git-policy`）：

| 档位 | 允许自动运行的范围 |
| --- | --- |
| **`read`（只读 Git 检查）** | 放行 `status`、`diff`（无 `--output`/`--ext-diff`）、`log`、`show`、`branch`（仅查看列表或当前分支，拦截增删改参数）、`rev-parse`、`ls-files`、`blame`、`grep`（无外部传呼器）及只读 `config --get/--list`，自动附带 `--no-pager --no-optional-locks` 避免改写索引锁。 |
| **`write`（读写与远端 Git 操作）** | 在 `read` 基础上放行 `add`、`commit`、`checkout`/`switch`、`stash`、`pull`、`push` 等仓库修改与远端同步操作；仍强制拦截 `config` 写入、`filter-branch`、`--exec`、`submodule foreach`、`bisect run` 等高危子命令。 |

混用其他 Shell 指令、使用重定向或超出当前档位的 Git 请求会自动回退至人工审批卡。切换到非「全自动」模式时自动暂停，重启工作台后默认关闭（`off`）。

### 连接与读取故障

如果 Gemini 回复「我只是个语言模型」，可明确指定工具和文件，例如「请通过工作台读取 README.md，然后介绍这个项目」。也可停止连接，展开 **手动传递**，点 **准备项目介绍**。按当前权限确认读取后，点 **复制普通提问**，将带文件资料的问题粘到 Gemini。

如果 Gemini 列目录时只回复 `{"path":"."}`，点回复下的 **在本机查看目录**。工作台优先展开本轮已取得的同路径清单。尚未读取时，按当前工具权限读取一次，只在本机展示。目录卡分别显示文件与子目录，点 **其余 N 项** 可继续查看。

## 从源码运行与扩展

```sh
git clone https://github.com/L3theEden/gemini-local-desk.git
cd gemini-local-desk
python3 -m localdesk "/path/to/project" --tasks examples/tasks.json
python3 -m unittest discover -s tests -v
python3 scripts/build.py
```

添加命名任务时修改本机任务配置。新增工具时，定义规范字段、首轮速查和按需帮助，接入预览、执行和审批逻辑，再验证手动及自动入口。HTTP 接口、Mac App 和网页扩展共用这套实现。构建产物位于 `dist/`。[字段定义](../localdesk/tool_contract.py) · [聊天协议](../localdesk/protocol.py) · [开发指南](../AGENTS.md) · [MIT 许可证](../LICENSE)
