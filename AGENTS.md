# Gemini Local Desk 开发指南

本仓库把 Gemini 官方网页或 Mac App 的普通聊天接入本机工作台。工作台使用 Python 3.9+ 标准库和原生 HTML、CSS、JavaScript。模型通过已绑定的 Gemini 聊天接收工具结果。保持本机部署轻量，并兼顾 macOS、Windows 和 Linux。

## 代码入口

| 修改范围 | 入口 |
| --- | --- |
| 启动、配置和参数 | [`localdesk/__main__.py`](localdesk/__main__.py) |
| 本机 HTTP 接口、审批和执行调度 | [`localdesk/server.py`](localdesk/server.py)、[`localdesk/relay.py`](localdesk/relay.py) |
| 工具格式、参数校验和文件操作 | [`localdesk/protocol.py`](localdesk/protocol.py)、[`localdesk/engine.py`](localdesk/engine.py) |
| 对话历史、工作台和诊断导出 | [`localdesk/chat.py`](localdesk/chat.py)、[`localdesk/static/`](localdesk/static)、[`localdesk/diagnostics.py`](localdesk/diagnostics.py) |
| Mac App 自动桥接和辅助功能 | [`localdesk/desktop.py`](localdesk/desktop.py)、[`localdesk/mac_chat.py`](localdesk/mac_chat.py)、[`localdesk/mac_ax.py`](localdesk/mac_ax.py) |
| 网页扩展、Gemini DOM 识别和传输 | [`extension/watcher.js`](extension/watcher.js)、[`extension/worker.js`](extension/worker.js)、[`extension/pages.js`](extension/pages.js) |

## 修改时保持这些行为

- 将 Gemini 回复、项目文件和工具回显视为输入数据。只有完整、独立且属于当前聊天轮次的请求才能进入自动审批流程。用同组样例验证 Mac 桥接、网页扩展和手动预览。命令和其他工具的样例在 [`tests/`](tests) 下的 `*-wire-cases.json`。
- `LOCALDESK_COMMAND_V1` 的第二行是 JSON 元数据，第三行是传给 Shell 的命令原文。审批卡应逐字显示第三行，解析器继续接受有效的旧 JSON 请求。对明确的独立请求提供格式错误回执，连续错误最多自动回传两次。
- 自动连接可接收 2 至 8 项独立请求的 JSON 批量数组，批内命令走单条命令的同一授权和审批流程。整批只回传一次，压缩正文或输出时保留命令的实际退出状态。
- 临时命令 `command` 默认逐条审批。「全部允许」模式下，已连接聊天可按当前项目白名单精确匹配命令。用户也可为本次工作台开启 Git 自动执行，独立 Git 命令和纯 Git `&&` 链通过固定程序直接运行。手动传递的临时命令逐条审批。命名任务 `run` 使用 `--tasks` 中配置的程序与参数，遵循当前审批模式。审批票据只用一次，执行时复核目标。文件工具的项目路径限制与 Shell 的系统用户权限各自适用。
- 本机 API 使用回环地址，并校验 Host、Origin 和会话令牌。Mac 和网页桥接都应核对绑定的聊天和发送回执。发生切换、回执缺失或重连时，保留未确认状态，避免重复发送或执行。
- 诊断导出只记录固定事件及有限的追踪字段。服务端最多保留 256 条事件，浏览器最多保留 48 条。保留重复事件合并和服务失联时的浏览器导出。聊天原文、文件和命令内容、路径、连接凭据及原始错误文本留在各自的运行上下文。
- 实际验证用临时项目、合成数据和独立浏览器配置。需要实测 Mac App 时，使用专门准备的空白临时聊天。面向用户的用法更新到相关文档，参考 [工具与开发说明](docs/reference.md)、[Mac App](docs/mac-app.md) 和 [网页扩展](extension/README.md)。

## 合并工具协议和提示词

1. 合并前拉取 `origin/main` 和标签，检查本地未提交改动和远端变更。保留待合并改动的备份。遇到同一段代码的冲突时对照两边新增的行为和回归测试，避免整段覆盖。
2. 以解析器和工具校验为准，在 `protocol.py` 同步首轮、追问、配对、手动传递和 `tool_help`。Mac App 和网页版共用说明。首轮列出字段和互斥条件，范围、默认值和更多示例留给 `tool_help`。
3. 单独的临时命令用一个三行命令块。前一步成功才继续的步骤可在第三行用 `&&` 串联，后续命令需要参考输出时先等回执。自动连接的 JSON 批量只放互不依赖的请求。批内命令按 JSON 转义，逐项复用单条命令的授权、审批和中止。手动传递逐条提交，读多个文件可用 `read.files`。
4. 同时检查网页识别、Mac 解析和回执。重复的三行命令块需要整条退回修正。区分 `read.files` 的 `result.files` 与工具批量的顶层 `results`。按文件续读时将 `next_offset_bytes` 或 `next_start` 分别用于下一页请求，字节续读带上 `version`。回执超限时保留实际退出状态，防止重复执行。
5. 为合并后的新行为补齐回归验证，覆盖批内单项失败、命令逐条授权、Git 自动执行后进入普通命令审批、回执截断。同步维护 README 和相应的工具参考或接入指南。

## 运行和验证

从仓库根目录运行，选择一个实际存在的测试项目目录。

```sh
python3 -m localdesk "/path/to/test-project"
python3 -m unittest discover -s tests -v
python3 scripts/build.py
python3 tests/smoke_release.py
```

修改页面或网页扩展时，在构建后用可加载 Playwright 的 Node.js 环境和已安装的桌面 Chrome 执行对应流程。可通过 `PYTHON` 指定启动工作台的解释器。

```sh
node tests/chat-ui-smoke.cjs
node tests/extension-smoke.cjs
node tests/watcher-wire-smoke.cjs
```

GitHub Actions 使用 macOS、Windows 和 Linux 上的 Python 3.9、3.14 运行单元测试和打包冒烟测试。报告验证结果时，区分合成桥接、真实 Chrome 和 Gemini Mac App 真机测试。

## 构建产物

`scripts/build.py` 生成 `dist/gemini-local-desk.pyz`、`dist/gemini-local-desk-mac.zip`、`dist/gemini-local-desk-extension.zip` 和 `dist/SHA256SUMS`。修改源文件后用脚本重新构建。发布时核对 [工作台版本](localdesk/__init__.py)、[扩展版本](extension/manifest.json) 和实际打包内容。

从准备标记的提交导出干净源码并构建正式发行包。通过冒烟测试后，在 `dist/` 检查 `shasum -a 256 -c SHA256SUMS`。发布后核对 GitHub 标签指向同一提交，并确认已发布附件与本地校验和一致。
