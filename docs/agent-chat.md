# 在工作台里和 Gemini 聊项目

## 导出诊断信息

出现连接中断、请求没送出或工具出错时，点击左侧的 **导出诊断信息**，浏览器会下载一份 JSON。可以在断开 Gemini 后导出。若工作台服务已经退出，原页面仍可保存浏览器侧的诊断记录，报告会标明范围。

文件中有工作台版本、运行环境、当前连接状态和最近的事件时间线。事件使用固定名称，记录阶段、工具名称和 HTTP 状态等信息。聊天内容、项目路径、命令正文、文件内容、终端输出和连接凭据留在原来的位置。

服务最多保留 256 条事件，当前浏览器页面最多保留 48 条。服务会合并短时间内连续重复的相同事件，达到上限就淘汰最旧记录。事件在本次运行期间保存在内存中，建议先导出，再重启工作台或刷新页面。

## Gemini 发出的工具请求有错误时

收到一条独立的工具请求时，工作台会先检查格式。例如，`{"tool":"read","args":[]}` 中的 `args` 应当是对象。Desk 会保留原文，把原因和正确格式送回同一段 Gemini 聊天，等 Gemini 按原任务修正。修正后的写入和命令仍按当前批准方式处理。点击错误卡的 **查看原文** 可以核对 Gemini 实际发来的文字。

同一轮连续反馈两次格式错误后，工作台会显示下一次错误，等待你决定是否重发。工具参数不符合要求、文件不存在或审批后文件发生变化时，Gemini 也会收到该次操作的错误结果。聊天正文、表格和引用中的工具示例可以照常阅读。

## 按需查看工具说明

通过 Mac App 或网页连接，Gemini 都会收到相同的工具参数速查。可以直接说「找出 `src` 下所有 Python 文件，再读取其中两份的开头」。Gemini 可用 `search` 按路径模式查找，再用一条 `read` 的 `files` 读取选中的文件。升级后重新配对或开启空白聊天即可刷新说明。

如果希望先看多题问答的参数，可以说「先查看 `ask_user` 的工作台说明」。Gemini 会发送这样的工具请求。

```json
{"tool":"tool_help","args":{"tool":"ask_user"}}
```

工作台会直接把说明和示例送回当前聊天。Gemini 随后提交 `ask_user` 请求时，工作台才会显示问答卡。其他操作也按各自的权限处理。[完整工具参考](reference.md#工具能力与限制)

## 批量读取与连续命令

用 `read.files` 一次读取 1 至 8 个已知路径。每个文件可以只填路径，也可以单独指定行范围或字节范围。例如读取 README 前 20 行和变更日志从第 200 行起的 30 行。

```json
{"tool":"read","args":{"files":[{"path":"README.md","limit":20},{"path":"CHANGELOG.md","start":200,"limit":30}]}}
```

`read` 按行读取用 `start`、`limit`，按字节读取用 `offset_bytes`、`limit_bytes` 和续页用的 `version`。同一文件项选择其中一种。自动连接时，互不依赖的 2 至 8 个工具请求也可以一起提交，工作台逐项处理，从 `results` 按原顺序回传结果。[批量工具说明](batch-tool-requests.md)

需要依次运行命令时，Gemini 可先发一条三行命令，等回执再发下一条。同一回复里有多个三行命令块时，工作台会退回格式错误，请 Gemini 逐条重发。互不依赖的命令也可以用 JSON 放进工具批量，每项独立判断是否需要审批。若经常运行 Git，可在 **工具权限 → 全部允许** 勾选 **自动执行 Git 命令**。启用后，本次工作台的已连接聊天可自动运行从当前项目目录启动、符合条件的 Git 命令，包括提交和推送。[命令权限与限制](reference.md#命令白名单)

## 让 Gemini 创建文本文件

例如，在聊天中说「把校准数据写成 CSV。请直接创建 `reports/本周/校准.csv`，列名是位置、读数」。Gemini 可以向工作台发送下面的写入请求。

```json
{"tool":"write","args":{"path":"reports/本周/校准.csv","content":"位置,读数\n东侧,3\n西侧,4\n"}}
```

`path` 从选定的项目根目录算起，`content` 是完整文件内容。执行时工作台会创建缺少的 `reports/本周`。同一路径已有文本文件时，`write` 会替换它的全文。要保留文件中的其他内容，可以请 Gemini 使用 `edit` 修改指定片段。这个写文件接口也适用于 `.txt`、`.json`、`.py` 等 UTF-8 文本，单个文件上限为 128 KiB。

使用 **每次批准** 或 **只读批准** 时，写入卡会列出项目路径、待创建的父目录和内容差异。核对后点 **确认执行** 才会创建目录和文件。**读写批准** 和 **全部允许** 会自动写入。预览后若目标已被其他程序改动，工作台会要求重新预览，方便你核对最新内容。

## 把回答保存为 Markdown 或 Google 文档

- **保存到项目。** 在目标回答下点 **保存为 .md**，输入如 `报告/校准记录.md` 的路径，点 **预览保存** 查看待建目录及新增或覆盖的内容，最后点 **确认保存**。即使允许 Gemini 自动写文件，手动保存也要亲自确认。工作台保存这条回答的 Markdown 原文，包括表格和代码块。如果提示旧回答只剩预览，可以到原聊天取回全文。
- **导出到 Google 云端硬盘。** 在 Gemini 网页的目标回答下选 **分享和导出 → 导出到 Google 文档**。Mac App 可在该回答的操作菜单查找同名选项。导出会在当前 Google 账号的云端硬盘创建一份新文档。工作或学校账号的可用菜单取决于 Workspace 设置和客户端。[Google 官方导出说明](https://support.google.com/gemini/answer/14184041?hl=zh-Hans)
- **没有导出菜单时。** 在工作台的该条回答下展开 **导出到 Google 文档**，点 **复制回答（含表格）**，再点 **新建 Google 文档**。核对 Google 账号，点入新文档正文，按 ⌘V（Windows 用 Ctrl+V）粘贴富文本。核对表头、行数和最后一段，等待文档保存到云端硬盘。临时聊天离开后可能无法从历史记录重新打开，可以在离开前完成复制或保存。[Gemini 临时聊天说明](https://support.google.com/gemini/answer/13275745?hl=zh-Hans)

若工作台提示 **已复制 Markdown**，在 Google 文档正文中右键选择 **从 Markdown 粘贴**。浏览器阻止自动复制时，工作台会选中全文，按 ⌘C 或 Ctrl+C 复制，再用同一菜单粘贴。[Google 文档中的 Markdown](https://support.google.com/docs/answer/12014036?hl=zh-Hans)

## 多题问答

当一个决定会影响后续工作时，可以让 Gemini 先用 `ask_user` 提问。例如「我要给这个项目加一个导出功能。先问我想导出哪种格式、要哪些字段，等我选完再写方案。」

1. 每张卡片包含 1 至 4 题。导出格式可以是单选题，例如 CSV、JSON。导出字段可以是多选题，例如日期、地点、备注。
2. 逐题选择，或用自己的话回答。如果已经选了 CSV，还可以补充「使用 UTF-8 编码」。可以先翻看后面的题，再返回补答或修改。复核页会标出未答的问题，答齐后即可提交。
3. 进入核对页查看整组答案，再提交给 Gemini。自动连接会将答案一起传回原聊天。手动传递时，在工作台粘贴 Gemini 的完整问题请求，答完复制结果，再粘回原聊天。

答案只表达本轮偏好。接下来的文件修改、任务和临时命令仍按各自的权限处理。即使已选择「全部允许」，问答卡也会等待你作答。遇到不想回答的问题组，可以取消本次请求。

下面是一条 Gemini 可以发送的完整工具请求。每题的 `id` 在这一组内唯一。`multiple` 省略时为单选。

```json
{
  "tool": "ask_user",
  "args": {
    "questions": [
      {"id": "format", "question": "先支持哪种导出格式？", "options": ["CSV", "JSON"]},
      {"id": "fields", "question": "哪些字段要导出？", "options": ["日期", "地点", "备注"], "multiple": true}
    ]
  }
}
```

例如，选择 CSV 并补充编码要求、勾选日期和地点后，回执中的 `result.answers` 会同时包含两题。Gemini 可以区分勾选和补充的文字。

```json
{
  "format": {"question": "先支持哪种导出格式？", "selected": ["CSV"], "text": "使用 UTF-8 编码"},
  "fields": {"question": "哪些字段要导出？", "selected": ["日期", "地点"], "text": ""}
}
```

## 提问交互的设计依据

| 产品 | 官方资料中的做法 | Local Desk 的取舍 |
| --- | --- | --- |
| Claude Code | `AskUserQuestion` 一次可发 1 至 4 题。每题有选项和多选标记，客户端可以收集自定义文本，再把答案交还模型。[Claude Code Agent SDK](https://code.claude.com/docs/en/agent-sdk/user-input) | 将相互关联的决定放在同一组。单选、多选都允许自由填写和补充说明。 |
| OpenAI Codex | App Server 支持一次提出 1 至 3 个简短问题，并可提供自定义答案入口。响应按问题 ID 对应答案。[App Server 文档](https://developers.openai.com/codex/app-server/) · [官方响应类型](https://github.com/openai/codex/blob/main/codex-rs/app-server-protocol/schema/typescript/v2/ToolRequestUserInputResponse.ts) | 保留原题与稳定的 ID。即使返回前一题修改，答案仍对应同一问题。 |
| VS Code Copilot | 聊天中的问题卡支持单选、多选及自由输入。多题界面提供前后导航，辅助技术可以读出当前题号与总题数。[问题卡](https://code.visualstudio.com/updates/v1_109#_ask-questions-tool-experimental) · [题号与导航](https://code.visualstudio.com/updates/v1_110#_question-carousel-accessibility) | 在对话里逐题作答。提交前把各题与答案集中显示，方便检查遗漏或修改决定。 |

## 交互参考

| 参考产品 | 官方文档中的交互 | 在 Local Desk 中的应用 |
| --- | --- | --- |
| Pi | 写入工具接收路径与完整内容，写文件时一并创建父目录。[Pi 写入工具源码](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/write.ts) | 用一条请求创建一个嵌套目录下的文本文件，预览时列明路径和差异。 |
| Gemini Apps | 在底部输入框提问，回复出现在当前聊天，可以复制回答中的代码。[Gemini Apps 帮助](https://support.google.com/gemini/answer/13275745?hl=en) | 让提问和追问留在同一个输入框，把项目和连接设置移出消息正文。 |
| VS Code Agent | 工具需要授权时，聊天中展示正在请求的操作，用户可批准或拒绝。排查中断时，可以回看工具、文件和终端输出。[工具审批](https://code.visualstudio.com/docs/agents/run/approvals) · [恢复任务](https://code.visualstudio.com/docs/agents/guides/get-agent-back-on-track) | 审批与对应的工具调用放在一起，写入前展示差异。拒绝、执行失败和正常完成分别记录。 |
| Gemini CLI | 命令执行前可以请求确认，命令结束后模型能读取输出并处理错误。界面可按需展示可恢复错误的详情。[执行命令](https://geminicli.com/docs/cli/tutorials/shell-commands/) · [界面设置](https://geminicli.com/docs/cli/settings/) | 对话里保留操作名称和结果状态，详细输出按需展开。报错时给出具体原因和下一步。 |

## 两个窗口怎样配合

本地网页负责输入、查看回答和审批。在背后生成回答的仍是你连接的 Gemini 官方聊天。保留启动工作台的终端和绑定的聊天窗口或标签页。连接后可以把本地网页放在前台，连续追问同一个项目。

工具结果会送回相同的 Gemini 聊天。需要确认时，可在工作台检查文件路径、差异或命令参数。失败的命令可以展开查看实际退出码和输出，再决定是否修改要求。网页刷新后可重新读取这个工作台进程中的会话记录。

网页排版不完整时，可在该回复下点 **查看原文**。图像和交互内容可回到 Gemini App 查看。如果 Mac 连接已中断，回到原 App 聊天等回答完成，在工作台点 **接回原聊天**。旧连接无法核对时，可用配对码接入这条聊天，从下一问继续。[恢复步骤](mac-app.md#网页看不全或连接中断时)

若传输提示草稿冲突，请到绑定的 Gemini 聊天检查输入框。遇到登录或权限弹窗，按提示到对应窗口处理。聊天已切换或消息送达状态不确定时，请核对原聊天最后一条消息，再决定是否重连或重发。停止连接会阻止后续自动收发，它也会请求停止本次聊天启动的临时命令。已批准的命名任务仍可能运行到结束或超时。
