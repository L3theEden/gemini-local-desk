# 在工作台里和 Gemini 聊项目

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
| Gemini Apps | 在底部输入框提问，回复出现在当前聊天，可以复制回答中的代码。[Gemini Apps 帮助](https://support.google.com/gemini/answer/13275745?hl=en) | 让提问和追问留在同一个输入框，把项目和连接设置移出消息正文。 |
| VS Code Agent | 工具需要授权时，聊天中展示正在请求的操作，用户可批准或拒绝。排查中断时，可以回看工具、文件和终端输出。[工具审批](https://code.visualstudio.com/docs/agents/run/approvals) · [恢复任务](https://code.visualstudio.com/docs/agents/guides/get-agent-back-on-track) | 审批与对应的工具调用放在一起，写入前展示差异。拒绝、执行失败和正常完成分别记录。 |
| Gemini CLI | 命令执行前可以请求确认，命令结束后模型能读取输出并处理错误。界面可按需展示可恢复错误的详情。[执行命令](https://geminicli.com/docs/cli/tutorials/shell-commands/) · [界面设置](https://geminicli.com/docs/cli/settings/) | 对话里保留操作名称和结果状态，详细输出按需展开。报错时给出具体原因和下一步。 |

## 两个窗口怎样配合

本地网页负责输入、查看回答和审批。在背后生成回答的仍是你连接的 Gemini 官方聊天。保留启动工作台的终端和绑定的聊天窗口或标签页。连接后可以把本地网页放在前台，连续追问同一个项目。

工具结果会送回相同的 Gemini 聊天。需要确认时，可在工作台检查文件路径、差异或命令参数。失败的命令可以展开查看实际退出码和输出，再决定是否修改要求。网页刷新后可重新读取这个工作台进程中的会话记录。

若传输提示草稿冲突，请到绑定的 Gemini 聊天检查输入框。遇到登录或权限弹窗，按提示到对应窗口处理。聊天已切换或消息送达状态不确定时，请核对原聊天最后一条消息，再决定是否重连或重发。停止连接会阻止后续自动收发，它也会请求停止本次聊天启动的临时命令。已批准的命名任务仍可能运行到结束或超时。
