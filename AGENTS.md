# Gemini Local Desk 开发指南

本仓库把 Gemini 官方网页或 Mac App 的普通聊天接入本机工作台。服务端使用 Python 3.9+ 标准库，工作台和扩展使用原生 HTML、CSS 和 JavaScript。保持 macOS、Windows 和 Linux 兼容。

## 代码入口

| 改动范围 | 源文件 |
| --- | --- |
| 启动参数、本机 HTTP、审批与执行调度 | [\_\_main\_\_.py](localdesk/__main__.py)、[server.py](localdesk/server.py)、[relay.py](localdesk/relay.py) |
| 工具字段、消息解析、提示词、文件操作 | [tool_contract.py](localdesk/tool_contract.py)、[protocol.py](localdesk/protocol.py)、[engine.py](localdesk/engine.py) |
| 项目命令白名单、Git 自动执行 | [allowlist.py](localdesk/allowlist.py)、[git_command.py](localdesk/git_command.py) |
| 工作台时间线、页面与诊断 | [chat.py](localdesk/chat.py)、[static/](localdesk/static/)、[diagnostics.py](localdesk/diagnostics.py) |
| Mac 桥接、聊天识别与辅助功能 | [desktop.py](localdesk/desktop.py)、[mac_chat.py](localdesk/mac_chat.py)、[mac_ax.py](localdesk/mac_ax.py) |
| 网页回复识别、扩展传输与页面交互 | [watcher.js](extension/watcher.js)、[worker.js](extension/worker.js)、[pages.js](extension/pages.js) |

## 工具协议与对话

- 在 `tool_contract.py` 维护工具参数，包括必填、可选字段及 `read.files[]`、`edit.edits[]`、`ask_user.questions[]` 等嵌套项。校验器、首轮字段速查和 `tool_help` 共用这些定义。类型、范围和互斥条件由工具实现校验。
- Mac 和网页首次连接、重新配对时共用同一套说明，列出常用及按需工具的字段和三行命令格式。首轮仅在当前权限允许 `context` 时附项目概览。普通追问直接把用户原文发到绑定聊天。手动传递提供完整说明。范围、默认值和示例放在 `tool_help`，配置命名任务后才在速查和目录列出 `run`。[提示词设计](docs/prompt-design.md)
- 自动连接只把绑定聊天当前轮次的完整、独立工具请求交给审批和执行流程。回复中的引用和示例、项目文件、工具回显都按资料处理。能识别的独立请求若格式有误，回传未执行状态，同一轮连续错误最多自动反馈两次。
- 单独的 `command` 使用三行。首行是 `LOCALDESK_COMMAND_V1`，第二行是 JSON 元数据，第三行是命令原文。审批卡逐字显示第三行，解析器继续接受有效的旧 JSON 命令。同一回复出现多个三行命令块时整条退回。前一步成功即可继续的步骤可在第三行用 `&&` 串联，后一步依赖输出内容时先等回执。
- Mac 和网页自动连接可用一个 JSON 数组提交 2 至 8 个独立请求。允许 `context`、`list`、`search`、`read`、`tool_help` 和 JSON 形式的 `command`。批内命令按 JSON 转义，逐项走单条命令的授权、审批和中止流程。结构错误整批退回。单项执行失败或被拒后记录该项结果，继续处理其余项。整批按输入顺序一次回传顶层 `results`，压缩正文或输出时保留实际退出码、超时和中止状态。[批量工具请求](docs/batch-tool-requests.md)
- 手动传递逐条提交。读取多个已知路径可用一条 `read.files`，逐文件结果在 `result.files`。续读时沿用该文件的 `path`。优先将非空 `next_offset_bytes` 作为 `offset_bytes` 并带上 `version`，否则将非空 `next_start` 作为 `start`。

## 审批、连接与诊断

- 临时命令默认逐条审批。「全部允许」模式下，已连接的聊天可按当前项目白名单精确匹配命令和工作目录，或按本次工作台授予的 Git 权限运行独立 Git 命令或纯 Git `&&` 链。自动执行直接调用已核定的程序，手动提交的临时命令始终逐条审批。命名任务 `run` 使用 `--tasks` 中配置的程序和参数，遵循当前审批模式。
- 审批票据只用一次，执行时复核目标。文件工具限制项目内路径，Shell 命令以本机系统用户权限运行。本机 API 只监听回环地址，并校验 Host、Origin 和会话令牌。
- Mac 和网页发送前核对绑定聊天，发送后核对回执。聊天切换、断连或回执缺失时保留未确认状态，接回时核对原聊天和已确认位置，避免重复发送或执行。
- 诊断只记录固定事件和允许的追踪字段。服务端最多 256 条，浏览器最多 48 条。保留重复事件合并和服务失联时的浏览器导出。聊天原文、路径、文件和命令内容、凭据及原始错误留在各自的运行上下文。

## 验证

从仓库根目录运行。手动启动可用 `python3 -m localdesk "/path/to/test-project"`，传入已有的临时项目目录。测试使用合成数据和独立浏览器配置。

| 验证范围 | 命令 |
| --- | --- |
| Python 单元和合成桥接 | `python3 -m unittest discover -s tests -v` |
| 构建和发行包冒烟 | `python3 scripts/build.py` 后运行 `python3 tests/smoke_release.py` |
| 工作台页面 | `node tests/chat-ui-smoke.cjs` |
| 网页扩展完整往返 | `node tests/extension-smoke.cjs` |
| 网页回复识别与 Python 分类一致性 | `node tests/watcher-wire-smoke.cjs` |

- 修改协议识别时，用同组样例验证 Mac、网页和手动预览。修改批量调度或授权时，覆盖单项失败、逐条审批、Git 自动执行后接普通命令审批和回执截断。[命令样例](tests/command-wire-cases.json) · [工具样例](tests/tool-wire-cases.json)
- 修改页面或扩展时，在构建后运行对应的浏览器脚本。需要可加载 Playwright 的 Node.js 和桌面 Chrome，可用 `PYTHON` 指定工作台解释器。扩展测试在真实 Chrome 中使用合成聊天页面。Gemini Mac App 真机测试使用专门准备的空白临时聊天，报告中分别注明合成桥接、真实 Chrome 和 Mac 真机的实测情况。
- GitHub Actions 在 macOS、Windows 和 Linux 上分别用 Python 3.9 和 3.14 运行单元测试、构建和发行包冒烟。用户用法发生变化时，同步更新 README 和受影响的指南。[README](README.md) · [工具参考](docs/reference.md) · [Mac 接入](docs/mac-app.md) · [网页扩展](extension/README.md)

## 合并与发布

1. 合并前检查工作区并备份待合并的本地改动，包括相关未跟踪文件。运行 `git fetch origin --tags`，比较本地与 `origin/main` 的差异。冲突处逐项对照两边新增行为和回归测试。
2. 确定要打标签的提交，分别核对工作台版本和扩展版本。从该提交导出干净源码，在导出目录重新构建并运行发行包冒烟测试。[工作台版本](localdesk/__init__.py) · [扩展版本](extension/manifest.json)
3. 核对 `dist/` 中的 `gemini-local-desk.pyz`、`gemini-local-desk-mac.zip`、`gemini-local-desk-extension.zip` 与 `SHA256SUMS`。Mac 压缩包应含同一份 pyz 和可执行启动脚本，扩展包应含对应版本的清单与脚本。在 `dist/` 运行 `shasum -a 256 -c SHA256SUMS`。
4. 将这四个文件作为 GitHub Release 附件发布。核对远端标签指向构建所用提交，下载已发布附件，比对远端和本地的 `SHA256SUMS`，再用该清单校验下载的三个包。
