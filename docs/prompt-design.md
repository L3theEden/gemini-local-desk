# 工具说明如何进入对话

Gemini Local Desk 通过 Gemini 网页或 Mac App 的普通输入框发送消息。为让 Gemini 在第一次需要工具时就能写出有效请求，工作台在首轮给出调用协议和当前可用工具的字段。用户随后说「继续读下一页」时，工作台直接发送这句话。Gemini 可以根据原聊天里的读取回执决定从哪里续读，也可以用 `tool_help` 查分页规则。[首轮说明](../localdesk/protocol.py) · [追问队列](../localdesk/chat.py)

## Local Desk 何时发送什么

| 场景 | 进入 Gemini 聊天的内容 |
| --- | --- |
| 首次自动连接 | 连接标识、本机工具协议（含先读再改、改后验证退出码与**动态权限契约**，不写死静态档位禁令）、八个常用工具的规范参数速查、按需工具目录和 JSON 命令示例，以及用户的首问。留空首问会请求简短的连接确认。只有当前审批模式已允许 `context` 时，才会预读并附上项目概览与项目规范摘录（`AGENTS.md` / `CLAUDE.md` / `GEMINI.md` / `CONTRIBUTING.md`）。 |
| 已连接聊天里的普通追问 | 用户输入的原文，发到已经过核对的同一个聊天（不叠加冗余权限或系统前缀，中途切换权限档位由工作台实时执行审批或放行）。 |
| 工具执行结束 | 单次请求收到 `{"result":…}`，独立请求组成的批量收到一次 `{"results":[{"result":…},…]}`。多文件 `read` 的内容在单次回执的 `result.files`。即使输出截断，命令回执仍保留实际退出码。 |
| 工具请求需要修正 | 可识别的协议格式错误会收到未执行状态和格式示例，连续两次自动反馈后交由用户决定。字段或文件预览错误回传具体原因。发送回执缺失时，工作台保留未确认状态，先核对原聊天。 |
| 重新配对或手动传递 | 在已有 Mac 聊天重新配对时，工作台提供整套说明并要求回复配对码。接回可核对的原 Mac 聊天时，从已确认的位置继续。手动传递有自己的完整说明，可提交独立 JSON 对象或 2–8 项独立数组，命令始终逐项审批。 |

首轮速查使用 `tool_contract.py` 的必填与可选字段，包含 `read` 的三种形式和 `edit.edits`。`ask_user`、`move`、`remove` 按需查帮助。`run` 已合并为受信任 `command`，`mkdir` 只在引擎兼容。Mac、网页和手动入口共用同一份参数与解析器。首轮无项目资料的说明相对 1.12.0 缩短至少 15%。

`tool_help` 空参数返回目录，指定工具返回默认值、范围和示例。查询 `command` 可查看当前生效的受信任规则与 Git 档位。单发和批量命令统一 JSON。旧三行格式静默解析，连续第二次命令格式错误才提示免转义兜底；不会把错误请求修补成命令执行。

用户引用文件或撤销后，追问会附带一次明确标为纯数据的本机同步 JSON，没有这些资料时逐字保留用户原文。同 ID 重试复用已接受的消息，既不重复读取变动后的引用，也不重复发送撤销注记。压缩续接支持从当前对话或任意历史会话发起，从本机记录生成目标、文件路径、真实命令退出状态与上一场助手关键结论摘录，在新的空白聊天重新发送当前协议与交接摘要。[引用与续接](reference.md#会话引用撤销与续接)

## Pi 怎样组织同一段对话

核对版本为官方 `earendil-works/pi` 的 2026 年 12 月 4 日提交 `35690c6ded0c`。在这个版本中，一条新用户消息触发一次运行，工具调用又可在这次运行内触发下一次模型请求。[Pi 源码版本](https://github.com/earendil-works/pi/commit/35690c6ded0c2f8bd5d53055694c794efd028dc0)

- **首轮。** 默认系统提示含编码助手身份、当前可见工具的一行用途、使用规则、Pi 文档入口和工作目录。项目指令按配置加入。技能先列名称、说明和文件位置，任务匹配时才读取正文。默认内置工具是 `read`、`bash`、`edit`、`write`，活跃工具另有完整的结构化参数声明。例如 Pi 的 `read` 使用 `path`、`offset`、`limit`。[系统提示构造](https://github.com/earendil-works/pi/blob/35690c6ded0c2f8bd5d53055694c794efd028dc0/packages/coding-agent/src/core/system-prompt.ts#L150-L191) · [默认工具](https://github.com/earendil-works/pi/blob/35690c6ded0c2f8bd5d53055694c794efd028dc0/packages/coding-agent/src/core/sdk.ts#L65-L81) · [技能索引](https://github.com/earendil-works/pi/blob/35690c6ded0c2f8bd5d53055694c794efd028dc0/packages/coding-agent/src/core/skills.ts#L364-L393) · [read 实现](https://github.com/earendil-works/pi/blob/35690c6ded0c2f8bd5d53055694c794efd028dc0/packages/coding-agent/src/core/tools/read.ts#L234-L247)
- **普通追问和工具回合。** 对话记录追加一条 `user` 消息，另在系统段或工具集合变化时记录差异。模型发起工具调用后，运行循环追加与原调用关联的 `toolResult`。以 Pi 的 Google API 适配器为例，每次推理从保留的历史生成 `contents`，另传 `systemInstruction` 和当前 `functionDeclarations`。历史里的调用进入 `model` 消息的 `functionCall`，回执进入 `user` 消息的 `functionResponse`。[双轮测试](https://github.com/earendil-works/pi/blob/35690c6ded0c2f8bd5d53055694c794efd028dc0/packages/coding-agent/test/system-prompt-updates.test.ts#L28-L50) · [调用循环](https://github.com/earendil-works/pi/blob/35690c6ded0c2f8bd5d53055694c794efd028dc0/packages/agent/src/agent-loop.ts#L267-L316) · [Google 请求](https://github.com/earendil-works/pi/blob/35690c6ded0c2f8bd5d53055694c794efd028dc0/packages/ai/src/api/google-generative-ai.ts#L378-L409) · [调用与回执映射](https://github.com/earendil-works/pi/blob/35690c6ded0c2f8bd5d53055694c794efd028dc0/packages/ai/src/api/google-shared.ts#L319-L384)
- **按需发现和恢复。** 配置 MCP 服务器后，Pi 可让脚本发现其工具，设为 `deferred` 时可由 `tool_search` 加载匹配工具，设为 `direct` 时直接声明。恢复会话时从当前分支取历史。如果达到阈值或手动压缩，后续请求使用系统与工具快照、摘要和保留的近期消息。[MCP 工具可见性](https://github.com/earendil-works/pi/blob/35690c6ded0c2f8bd5d53055694c794efd028dc0/packages/coding-agent/docs/mcp.md#L218-L233) · [压缩策略](https://github.com/earendil-works/pi/blob/35690c6ded0c2f8bd5d53055694c794efd028dc0/packages/coding-agent/docs/compaction.md#L14-L39) · [会话恢复](https://github.com/earendil-works/pi/blob/35690c6ded0c2f8bd5d53055694c794efd028dc0/packages/coding-agent/src/core/session-manager.ts#L455-L474)

## DeepSeek Harness 怎样选择工具和历史

核对版本为 DeepSeek 官方于 2026 年 11 月 28 日发布的 `dsh-v0.2.3-alpha.3`，提交 `841f76d3c519`。以下以官方入口 `dsh web` 的默认 `standard` 预设和原生 DeepSeek Messages 适配器为例。[官方产品页](https://deepseek.com/harness/) · [发布版本](https://github.com/deepseek-ai/deepseek-harness/releases/tag/dsh-v0.2.3-alpha.3) · [默认预设](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/bundle/web-app/cordis.patch.yml#L673-L679)

- **首轮。** 系统头包括 Harness 身份、预设角色和已启用插件提供的指令。用户问题、工作目录及审批模式等运行信息、适用的项目指令、技能目录和时间提醒可作为各自的 `user` 角色消息进入历史。当前 Agent 可见的原生工具通过独立的 `tools` 数组声明，每项含 `name`、`description` 和 `input_schema`。官方的 `standard` 会话样例展示了这些消息的顺序。[预设配置](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/bundle/web-app/presets/standard.patch.yml#L11-L43) · [项目指令](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/context/agent-instructions/README.md#L128-L140) · [合成会话样例](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/snapshots/web/standard-dsh-doc/session.v4.jsonl#L9-L15) · [请求字段](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/llm/llm-deepseek/src/serialize.ts#L147-L167)
- **普通追问和工具回合。** 普通追问在历史中追加用户消息，系统段和运行信息仅在变化时追加更新。每次请求都从当前保留的消息和工具声明构建。Messages 把首个系统头放在顶层 `system`，把模型的 `tool_use` 放在 `assistant` 消息中，下一条 `user` 消息用带相同 ID 的 `tool_result` 回传结果。适配器根据模型能力处理后续系统更新。临近上下文上限时，Harness 可另发一次摘要请求，保留近期原文，并在下次模型请求前重建系统头。[请求组装](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/core/agent-loop/src/agent.ts#L705-L723) · [Messages 角色映射](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/llm/llm-deepseek/src/serialize.ts#L83-L143) · [系统更新与缓存前缀](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/core/system-prompt/README.md#L165-L199) · [摘要与恢复](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/compaction/compaction-basic/README.md#L125-L135)
- **按需发现。** 普通技能只在目录中给名称和短描述，调用 `skill` 才返回正文。已配置的 MCP 服务器默认直接声明工具。单独设为 `on-demand` 后，系统提示只列该服务器的工具名和一行说明。Agent 调用 `mcp__<server>__load_tools` 选择一个或多个名字，完整签名从下一步生效。可选的 PTC 预设采用另一种形式，只对模型暴露一个顶层 `run_code`，并在系统提示提供工具的 TypeScript SDK。[技能目录](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/skill/tool-skill/README.md#L111-L148) · [MCP 配置与加载](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/mcp/mcp-client/README.md#L69-L109) · [PTC 注册表](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/core/tool-registry-ptc/README.md#L25-L41)

在 DeepSeek API 层，模型和接口还会影响哪些声明立即进入模型上下文。例如 `deepseek-flash` 的 Messages 请求允许先在 HTTP 的 `tools` 中发送标有 `defer_loading` 的定义，稍后在历史中激活它。后续请求需要重放加载记录，稳定的前缀有机会命中缓存。Chat Completions 直接公开当次提交的工具，`deepseek-v4-pro` 也只支持立即加载。[DeepSeek 官方工具加载说明](https://api-docs.deepseek.com/guides/tool_calls/#deferred-tool-loading)

对 Local Desk，可以从本机核对发出的首轮、问题和回执文本。Gemini 消费端自行构建模型请求，桥接不能设置 API 的系统消息或原生工具字段。本次核对没有测量 Gemini 实际保留的上下文、输入 token 或缓存命中率。减少普通追问的固定前缀，能确定减少的是工作台每次写入聊天的文字。[网页桥接](../extension/watcher.js) · [Mac 桥接](../localdesk/desktop.py)
