# Gemini Local Desk 开发指南

本仓库把 Gemini 官方网页或 Mac App 的普通聊天接入本机工作台。服务端使用 Python 3.9+ 标准库，工作台和扩展使用原生 HTML、CSS 和 JavaScript。保持 macOS、Windows 和 Linux 兼容。

## 代码入口

| 改动范围 | 源文件 |
| --- | --- |
| 启动参数、本机 HTTP、审批与执行调度 | [\_\_main\_\_.py](localdesk/__main__.py)、[server.py](localdesk/server.py)、[relay.py](localdesk/relay.py) |
| 工具字段、消息解析、提示词、文件操作 | [tool_contract.py](localdesk/tool_contract.py)、[protocol.py](localdesk/protocol.py)、[engine.py](localdesk/engine.py) |
| 项目命令白名单、Git 自动执行 | [allowlist.py](localdesk/allowlist.py)、[git_command.py](localdesk/git_command.py) |
| 会话存储、文件引用与续接 | [workbench.py](localdesk/workbench.py)、[workspaces.py](localdesk/workspaces.py)、[attachments.py](localdesk/attachments.py)、[handoff.py](localdesk/handoff.py) |
| 文件快照、冲突回退与差异 | [checkpoints.py](localdesk/checkpoints.py)、[engine.py](localdesk/engine.py) |
| 工作台时间线、页面与诊断 | [chat.py](localdesk/chat.py)、[static/](localdesk/static/)、[diagnostics.py](localdesk/diagnostics.py) |
| Mac 桥接、聊天识别与辅助功能 | [desktop.py](localdesk/desktop.py)、[mac_chat.py](localdesk/mac_chat.py)、[mac_ax.py](localdesk/mac_ax.py) |
| 网页回复识别、扩展传输与页面交互 | [watcher.js](extension/watcher.js)、[worker.js](extension/worker.js)、[pages.js](extension/pages.js) |

## 工具协议与对话

- 在 `tool_contract.py` 维护工具参数，包括必填、可选字段及 `read.files[]`、`edit.edits[]`、`ask_user.questions[]` 等嵌套项。校验器、首轮字段速查和 `tool_help` 共用这些定义。类型、范围和互斥条件由工具实现校验。
- Mac 和网页首次连接、重新配对共用 JSON 协议与八个常用工具的规范字段，按需工具 `ask_user`、`move`、`remove` 只给目录提示，细节用 `tool_help` 查询。`run` 不再可调用；`--tasks` 只映射会话级受信任 `command`。`mkdir` 仅保留引擎兼容。允许 `context` 的模式才读取项目概览与至多 3 KiB 的 `AGENTS.md` / `CONTRIBUTING.md`。普通无引用、无撤销同步的追问保持原文。[提示词设计](docs/prompt-design.md)
- 自动连接只把绑定聊天当前轮次的完整、独立工具请求交给审批和执行流程。回复中的引用和示例、项目文件、工具回显都按资料处理。能识别的独立请求若格式有误，回传未执行状态，同一轮连续错误最多自动反馈两次。
- `command` 单发和批量均使用 JSON，审批卡逐字展示解码后的命令，不修复或猜测内容。保留 `LOCALDESK_COMMAND_V1` 三行解析，连续第二次命令格式错误才提示它。多个三行块整条退回。`&&` 仅用于前一步成功即可继续，依赖输出时等待回执。默认逐条审批，明确授权的精确规则或当前 Git 档位才自动执行。
- Mac、网页和手动传递均可用一个 JSON 数组提交 2 至 8 个独立请求。允许 `context`、`list`、`search`、`read`、`tool_help` 和 JSON 形式的 `command`。批内命令按 JSON 转义，逐项走单条命令的授权、审批和中止流程。结构错误整批退回。单项执行失败或被拒后记录该项结果，继续处理其余项。整批按输入顺序一次回传顶层 `results`，压缩正文或输出时保留实际退出码、超时和中止状态。[批量工具请求](docs/batch-tool-requests.md)
- 手动批量队列与自动桥接隔离，在 `/api/overview` 恢复当前审批或已有整批回执。手动命令始终逐项审批。读取多个已知路径可用一条 `read.files`，逐文件结果在 `result.files`。续读时沿用该文件的 `path`。优先将非空 `next_offset_bytes` 作为 `offset_bytes` 并带上 `version`，否则将非空 `next_start` 作为 `start`。

## 审批、连接与诊断

- 临时命令默认逐条审批。「全自动」模式下，已连接的聊天可按当前项目白名单精确匹配命令和工作目录，或按本次工作台授予的 Git 权限运行独立 Git 命令或纯 Git `&&` 链。自动执行直接调用已核定的程序，手动提交的临时命令始终逐条审批。旧 `--tasks` 数组仅在当前项目映射会话受信任命令，切换项目时清空。Git 分为只读与读写两档，只在全自动模式生效，重启、切换工作区后关闭。
- `write`、`edit`、`move`、`remove` 执行前保存可恢复快照。总预算 32 MiB，预算不足不修改文件。`remove` 在询问、只读、读写下强制审批，全自动仅在可恢复时执行。撤销先核对当前指纹，冲突生成新差异与一次性确认票据，执行时再复核；禁止直接传 `force`。撤销后下一问同步一次路径，重试不得重复注入。
- 正常 CLI 启动启用私有 JSONL，嵌入式 `DeskServer` 测试可显式传临时 `state_dir`。历史只读，不能恢复审批或发送状态。单会话 2 MiB、单项目 20 场、最近项目 10 项，大工具结果保留至多 4 KiB 摘要与真实退出状态。切换工作区必须空闲并轮换引擎、规则和会话，旧票据全部失效。
- 历史分页 `before=0` 取最新 80 条，正整数为排他消息索引，后续使用 `next_before`；前端锁定并发加载，并丢弃切换视图后的旧回包。复制 Markdown 读取全部已保存记录，保持容量截断提示。重命名同样受 2 MiB 预算约束；移除项目记录在删除前检查目录、元数据和所有待删项，拒绝链接与非私有记录。命令重跑走手动审批，不使用自动 Git 授权，也不覆盖手动草稿。
- `@` 用户引用最多 5 项，文件每项 16 KiB、序列化资料总计 32 KiB、目录 100 项。沿用文件安全规则；主动选择视为当次授权。字面 `@.env` 等保护路径也在服务端发送前拦截。续接摘要只使用本机真实结果，包括失败命令的退出码，保留父会话标识与原目标。
- 审批票据只用一次，执行时复核目标。文件工具限制项目内路径，Shell 命令以本机系统用户权限运行。本机 API 只监听回环地址，并校验 Host、Origin 和会话令牌。
- Mac 和网页发送前核对绑定聊天，发送后核对回执。聊天切换、断连或回执缺失时保留未确认状态，接回时核对原聊天和已确认位置，避免重复发送或执行。
- Mac 表格同时覆盖原生 `AXTable` 和回复容器原始 Markdown 两种布局；采用原文时不重复采集后代文字，仍等待整条回复的操作栏。表内复制按钮与回复复制按钮可能共用 `copy-button`，不能仅据此判定完成。回归需覆盖用户表格、表格内工具 JSON 仅作资料及生成中的表格。
- 诊断只记录固定事件和允许的追踪字段。服务端最多 256 条，浏览器最多 48 条。保留重复事件合并和服务失联时的浏览器导出。聊天原文、路径、文件和命令内容、凭据及原始错误留在各自的运行上下文。

## 验证

从仓库根目录运行。手动启动可用 `python3 -m localdesk "/path/to/test-project"`，传入已有的临时项目目录。测试使用合成数据和独立浏览器配置。

| 验证范围 | 命令 |
| --- | --- |
| Python 单元和合成桥接 | `python3 -m unittest discover -s tests -v` |
| 构建和发行包冒烟 | `python3 scripts/build.py` 后运行 `python3 tests/smoke_release.py` |
| 工作台页面 | `node tests/chat-ui-smoke.cjs` 与 `node tests/v2-ui-smoke.cjs` |
| 验真工作台布局、主题与授权交互 | `node tests/proof-ui-smoke.cjs` |
| 侧栏与弹层动效、点外关闭及焦点恢复 | `node tests/motion-ui-smoke.cjs` |
| 历史分页、会话管理、完整复制与本机命令重跑 | `node tests/manage-ui-smoke.cjs` |
| 右侧面板风格、白名单规则与项目推荐交互 | `node tests/drawer-ui-smoke.cjs` |
| 网页扩展完整往返 | `node tests/extension-smoke.cjs` |
| 网页回复识别与 Python 分类一致性 | `node tests/watcher-wire-smoke.cjs` |

- 修改协议识别时，用同组样例验证 Mac、网页和手动预览。修改批量调度或授权时，覆盖单项失败、逐条审批、Git 自动执行后接普通命令审批和回执截断。[命令样例](tests/command-wire-cases.json) · [工具样例](tests/tool-wire-cases.json)
- 修改页面或扩展时，在构建后运行对应的浏览器脚本。需要可加载 Playwright 的 Node.js 和桌面 Chrome，可用 `PYTHON` 指定工作台解释器。扩展测试在真实 Chrome 中使用合成聊天页面。Gemini Mac App 真机测试使用专门准备的空白临时聊天，报告中分别注明合成桥接、真实 Chrome 和 Mac 真机的实测情况。
- UI 使用墨黑/校样白双主题、朱红强调、13/14/18px 三正文尺度和离线品牌 PNG。保持工具提案原文完整、批量命令逐条审批与全自动授权边界；不模拟后端未提供的流式输出、耗时或状态。重构需检查桌面与 390×844 窄屏、键盘/焦点、减少动态效果和对比度。[UI 落地](docs/ui-implementation.md)
- 七个右侧检查面板共用 `.drawer-head` 与独立滚动 `.drawer-body`；冲突回退的标题关闭、点外及 Esc 都取消同一票据，忙时不可关闭。白名单按生效状态、已信任规则、Git 权限、推荐、手动登记排列；64 条计数不含启动任务。推荐缓存绑定项目并失效旧回包，普通轮询不得启用启动任务的移除按钮或覆盖手动草稿。Git 档位不覆盖精确白名单，非全自动仅暂停；帮助和错误必须在相应面板内可见。[白名单原型](docs/allowlist-drawer-preview.html)
- GitHub Actions 在 macOS、Windows 和 Linux 上分别用 Python 3.9 和 3.14 运行单元测试、构建和发行包冒烟。用户用法发生变化时，同步更新 README 和受影响的指南。[README](README.md) · [工具参考](docs/reference.md) · [Mac 接入](docs/mac-app.md) · [网页扩展](extension/README.md)

## 合并与发布

1. 合并前检查工作区并备份待合并的本地改动，包括相关未跟踪文件。运行 `git fetch origin --tags`，比较本地与 `origin/main` 的差异。冲突处逐项对照两边新增行为和回归测试。
2. 确定要打标签的提交，分别核对工作台版本和扩展版本。从该提交导出干净源码，在导出目录重新构建并运行发行包冒烟测试。[工作台版本](localdesk/__init__.py) · [扩展版本](extension/manifest.json)
3. 核对 `dist/` 中的 `gemini-local-desk.pyz`、`gemini-local-desk-mac.zip`、`gemini-local-desk-extension.zip` 与 `SHA256SUMS`。Mac 压缩包应含同一份 pyz 和可执行启动脚本，扩展包应含对应版本的清单与脚本。在 `dist/` 运行 `shasum -a 256 -c SHA256SUMS`。
4. 将这四个文件作为 GitHub Release 附件发布。核对远端标签指向构建所用提交，下载已发布附件，比对远端和本地的 `SHA256SUMS`，再用该清单校验下载的三个包。
