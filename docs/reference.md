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

## 命令与命名任务

可以直接说「请提出一条命令运行这个项目的测试，等我确认」。工作台会展示完整命令、解释器、工作目录和执行时限。点确认才会启动，也可以拒绝。运行中可以中止，结束后可以看退出码和输出。每次新提议都需要重新确认，包括使用「全部允许」时；登记到命令白名单的前缀命令除外，见[权限与手动传递](#权限与手动传递)。较慢的测试可以在提问时说明「预计耗时两分钟，请申请 120 秒」。

常用的固定命令可以登记为命名任务。启动时用 `--tasks` 指定配置，默认任务列表为空。例如，把下面的内容保存为项目目录之外的 `tasks.json`，即可让 Gemini 按任务名查看 Git 工作区状态。

```json
{
  "git-status": ["git", "--no-optional-locks", "status", "--short", "--branch"]
}
```

```sh
python3 gemini-local-desk.pyz "/path/to/project" --tasks "/path/to/tasks.json"
```

现在可以在聊天里说「运行 git-status，告诉我哪些文件还没提交」。要加入项目测试，可在配置中登记测试程序和固定参数。优先使用可执行程序的绝对路径，尤其是在 Windows 上。修改配置后重启工作台即可生效。[Git 任务示例](../examples/tasks.json)

Gemini 提交临时命令时，单独发送以下三行。第二行可用 `{}` 采用项目根目录与默认的 30 秒时限，第三行直接填写 Shell 命令原文。工作台也接受有效的旧 JSON 请求。

```text
LOCALDESK_COMMAND_V1
{"cwd":".","timeout_seconds":30}
grep -nE 'ExcelUtil\.fill' src/sample.txt
```

审批卡会显示实际工作目录、时限及传给 Shell 的完整命令。如果旧 JSON 漏写反斜杠转义，工作台保留回复原文，并将可识别的格式错误送回 Gemini 修正。同一轮最多自动反馈两次，再次出错时等待用户。可点击 **让 Gemini 重发命令** 手动继续。修正后的命令仍按命令白名单与当前权限处理。

命名任务使用固定的程序和参数。临时命令使用本机系统 Shell，可使用管道、重定向和程序参数。两种命令都以启动工作台的系统用户权限运行。项目目录是命令的起始位置，命令调用的程序仍能访问该账户有权限的其他资源。

## 工具能力与限制

Mac App 和网页版共用一套工具说明。连接时提供项目概览、列目录、搜索、读写、局部编辑和临时命令的常用格式。从工作台追问时会附上一段简短提醒。Gemini 可以调用 `tool_help` 查询其他工具或查看参数细节。空参数返回工具目录，指定工具名则返回该工具的说明和示例。查看说明在各审批模式下都可直接执行，实际操作按当前模式审批。

升级后，请连接新的 Gemini 聊天，或重新配对要继续使用的聊天。这样 Gemini 会收到新版工具说明。手动传递时，请先复制并发送当前工作台的工具说明。

### 常用工具

| 工具 | 范围 |
| --- | --- |
| `context` | 读取根目录至多 32 项和一份 README 摘录（前 32 行，最多 3 KiB）。无可用 README 时，从 package.json、pyproject.toml、Cargo.toml 或 setup.cfg 中提取一份项目名称和描述。 |
| `list` | 列出指定目录的直接子项，每页最多 200 项。大目录可按 `next_offset` 取下一页，最多扫描 4,000 项。 |
| `search` | 默认用 `query` 按名称片段搜索，优先列出精确匹配。使用 `mode: "content"` 按固定文本搜索正文，返回路径、行列及摘录。使用 `mode: "glob"` 和 `glob` 按路径模式搜索。 |
| `read` | 单文件使用 `path`，按行读取至多 128 KiB 的 UTF-8 普通文件，也可用 `offset_bytes` 分段读取至多 8 MiB 的文件。每页至多 32 KiB。长行可按返回的 `next_offset_bytes` 继续读取。批量读取使用 `files`，最多 8 项。 |
| `edit` | 精确替换一处原文，或提交 1 至 32 处同文件修改，一次核对差异、一次写入。所有片段均匹配同一份原文，片段缺失、重复或有重叠时整组退回。可以在聊天里用普通换行编辑 Windows CRLF 文本，写回时保留 CRLF。原文未匹配、匹配多处或审批后文件已变化时，会返回原因供核对。 |
| `write` | 按项目相对路径新建或整体替换 128 KiB 以内的 UTF-8 文本文件，同时创建缺少的父目录。需要批准时显示差异，执行时复核目录和文件版本，再原子写入文件。 |
| `command` | 提出一条临时 Shell 命令，可指定项目内的工作目录。默认每条都须确认，命中命令白名单时在只读、读写、全部允许模式自动执行；支持用户中止。默认时限 30 秒，可用 `timeout_seconds` 申请 1 至 600 秒。最多保留 32 KiB 输出末尾。 |

名称、正文和路径模式共用 `search`。每次发送一条独立请求。

| 想查的内容 | 请求示例 |
| --- | --- |
| 名称含 `WorkbookBuilder` | `{"tool":"search","args":{"query":"WorkbookBuilder"}}` |
| Python 文件中含「开始监听」的正文 | `{"tool":"search","args":{"mode":"content","query":"开始监听","glob":"*.py"}}` |
| 匹配 `src/**/*.py` 的路径 | `{"tool":"search","args":{"mode":"glob","glob":"src/**/*.py"}}` |

已知多个文件路径时，一次 `read` 即可批量读取。回执使用 `result.tool: "read"`，在 `result.files` 中按原顺序返回各项内容或错误。每项可给路径字符串或含 `path`、`start`、`limit` 的对象。默认每项 40 行，总正文预算 32 KiB，按项均分。

```json
{"tool":"read","args":{"files":["README.md",{"path":"src/main.py","start":10,"limit":20}]}}
```

从旧版迁移时，将 `find` 的 `pattern` 改为 `search` 的 `mode: "glob"` 和 `glob`。原 `grep` 请求改用 `search` 的 `mode: "content"` 和 `query`。原 `read_many` 请求改用 `read`，保留 `files` 参数。

### 按需查询的工具

| 工具 | 范围 |
| --- | --- |
| `tool_help` | 用 `{"tool":"tool_help","args":{}}` 查看工具目录。若想查看某一工具的参数和示例，可在 `args.tool` 填写工具名。 |
| `ask_user` | 一次提出 1 至 4 个澄清问题。每题提供 2 至 5 个选项，支持单选、多选和自定义文本，由用户核对后统一提交。 |
| `mkdir` | 在已有的父目录下新建一级空目录。用 `write` 创建文件时，缺少的父目录会一起创建。 |
| `run` | 运行一个固定参数的命名任务。配置任务后，工具目录才会列出 `run`，也可单独用 `tool_help` 查看已配置的名称。时限为 30 秒，持续读取标准输出和错误输出。日志过长时保留末尾 32 KiB、截断标记和实际退出码。 |

文件工具使用项目相对路径，过滤点开头的名称、常见密钥名称、链接和特殊文件。过滤基于名称，普通文件仍可能含有敏感内容。自动连接会把工具结果发给绑定的 Gemini 聊天。若需逐字挑选回传内容，可选手动传递。

名称搜索最多扫描 65,536 项、16,384 个目录，每个目录最多扫描 4,096 项。正文搜索每次最多检查 256 份文件、读取 4 MiB，每份须为 128 KiB 以内的 UTF-8 文本。可用 `path` 和 `glob` 缩小范围。默认跳过 `node_modules`、`__pycache__`、`target`、`build`、`dist` 和 `vendor` 的内部文件。需要时可指定这些目录为起点。`next_offset` 表示还有一页，`scan_truncated` 则表示扫描未覆盖整个范围。

例如，项目配置了名为 `check` 的任务后，可以在同一聊天说「找到默认值 12 的实现，把它改成 18，运行 check，告诉我改了哪一行、检查是否通过」。模型可以先搜索、读到具体实现，提交一处可审阅的修改，再按实际命令输出汇报结果。

工作台仅监听 `127.0.0.1`。API 校验本机来源、主机地址和每次启动随机生成的令牌。文件和命令的操作预览有效期为五分钟，问答卡有效期为三十分钟。会话和审批保存在内存中，命令白名单例外，保存在本机文件并随启动载入。命令的系统权限独立于文件工具的路径检查。

## 权限与手动传递

工具权限只在本次工作台进程中生效；命令白名单例外，保存在 `~/.gemini-local-desk/allowlist.json` 并在启动时载入。更改设置后，新请求采用新权限，已有待审请求仍按原决定处理。需要逐字核对传给 Gemini 的内容时，停止自动连接后展开 **手动传递**，复制工具说明、粘贴完整请求，预览并按当前权限处理，再把结果复制回原聊天。

### 命令白名单

在侧栏「工具权限 → 命令白名单」中添加或移除条目，也可以在批准临时命令时勾选 **同时加入命令白名单**。条目按空格拆分后与命令开头的词完全一致才命中：`git status` 放行 `git status --short`，不放行 `git push` 或 `git statusx`。含 `; | & < > ^ %`、反引号或 `$(` 的命令永远不会自动执行，仍逐条批准，以防拼接第二条语句绕过审核。白名单仅在只读批准、读写批准、全部允许三种模式生效，「每次批准」始终逐条确认。

白名单以 UTF-8 JSON 字符串数组保存在 `~/.gemini-local-desk/allowlist.json`，所有项目共用，最多 64 条、64 KiB，写入采用临时文件加原子替换。文件损坏或超出上限时启动会提示失败，修正或删除该文件后重启即可。

首次启动会在用户目录生成一份默认白名单，包含常用只读命令：`date`、`echo`、`git diff`、`git log`、`git show`、`git status`、`pwd`。已有文件不会被改动，删除个别条目后重启也不会恢复；删除整个文件再启动则会重新生成默认清单。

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

添加项目命令只需修改任务配置。新增工具时，在 [批准策略](../localdesk/relay.py) 中指定哪些模式允许自动执行，在 [engine.py](../localdesk/engine.py) 中实现预览和执行，更新 [聊天协议](../localdesk/protocol.py) 中的参数说明，并补充边界测试。HTTP 接口、桌面 App 的文本流程和网页扩展共用这套实现。构建产物位于 `dist/`。项目使用 [MIT 许可证](../LICENSE)。
