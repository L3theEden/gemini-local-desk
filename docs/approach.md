# 企业账号普通聊天如何接入本地项目

核对日期为 2026 年 12 月 3 日。这里讨论登录公司账号的 Gemini 网页聊天和 Mac 桌面 App 聊天。前提是公司电脑允许运行 Python、访问回环地址，并允许相应的客户端连接方式。

## 为什么采用本地工作台

两种入口都能用普通聊天收发文本。Gemini 按约定格式提出工具请求，工作台对照当前批准方式，决定执行或等待确认，再把执行结果送回原聊天。本机命名任务可以封装一个已有的测试脚本。

| 普通聊天入口 | 连接方式 |
| --- | --- |
| Gemini Mac App | 通过 macOS 辅助功能读取指定聊天中新完成的模型回复，将结果填入该聊天并发送。首次使用需要系统的辅助功能授权。[桌面端使用说明](mac-app.md) |
| Gemini 网页 | 扩展配对工作台与聊天标签页，从新完成的模型回复取请求、等待批准或自动执行，再回传结果。[扩展使用说明](../extension/README.md) |
| 只允许复制文本的设备 | 继续使用工作台的手动传递入口，自行挑选发送的消息和结果。 |

## 可选入口及适用条件

| 入口 | 如何连到电脑 | 在当前场景中的取舍 |
| --- | --- | --- |
| Mac App 的 Task | 在 Task 的 Connected folders 下添加文件夹，Gemini 即可处理其中的文件。 | 适用于账号和客户端已开放 Task 的场景。现有普通聊天缺少该文件夹入口。[Google 帮助](https://support.google.com/gemini/answer/17208717?hl=en) |
| 原生自定义 MCP | 在 Gemini 网页的 Connected Apps 中添加服务 URL。Gemini-Bridge 用 HTTPS 隧道或反向代理连接本机服务。 | Google 当前将用户自行添加自定义应用的功能限于符合条件的个人账号。另行部署桥接服务无法赋予工作账号这个入口。[Google 帮助](https://support.google.com/gemini/answer/17209137?hl=en) · [Gemini-Bridge](https://github.com/Sword-New-New/Gemini-Bridge) |
| MCP SuperAssistant | 浏览器扩展识别聊天回复中的工具调用，通过本地代理调用 MCP 工具并把结果插回对话。 | 只用网页版、可安装扩展和本地代理时，能减少手工往返。扩展作用于浏览器页面，桌面 App 的聊天框需要另一种交接方式。[项目说明](https://github.com/srbhptl39/MCP-SuperAssistant) |

## 数据与命令的边界

工作台在本机操作项目。自动连接会把工具输出送进绑定的 Gemini 聊天，由 Gemini 处理。用户在本机设置四档批准方式，可以随时停止连接。手动传递时，用户自行决定回传哪些内容。

命名任务由本机使用者预先指定程序和参数。从 v0.5 起，Gemini 还可以提出临时命令，每次都需要用户在工作台核对并确认。任务以启动工作台的系统用户权限运行。例如，测试任务会执行项目内的测试代码，允许模型修改测试后再次运行，也会执行这些修改。因此命名任务应限于自己信任的项目与脚本。

上表依据公开文档与项目说明。企业租户里实际显示的入口、工具回复格式及复制粘贴策略，取决于使用中的账号、模型和设备。

## 定位文件与读取上下文

| 场景 | 对照与优先级 | 工作台用法 |
| --- | --- | --- |
| 知道类名，目录未知 | Pi 提供 `find`、`grep`、`ls`。工作台已有对应工具，但 1.4.0 的 Mac 追问和配对说明只教模型列目录、读路径。优先让模型直接找到目标。[Pi 内置工具源码](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/index.ts) | 问「找出 DemoWorkbookBuilder 的源码」。`search(query)` 搜文件名，返回可直接读取的相对路径。文件名搜索只枚举目录项。 |
| 从一段正文找实现 | Pi 提供文本搜索，Codex 的探索流程也使用 `rg` 定位匹配位置。[Pi 工具](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/grep.ts) · [Codex 探索与读取指南](https://developers.openai.com/cookbook/examples/gpt-5/codex_prompting_guide) | 用 `search(query, mode="content", glob="*.java")` 定位实现，或沿用 `grep`。工作台展示相对路径、行列、摘录和翻页位置。 |
| 已知几处相关实现 | Codex 指南建议把互相独立的读取放在同一批。逐条往返 Gemini 会增加等待时间和审批次数。[Codex 批量读取指南](https://developers.openai.com/cookbook/examples/gpt-5/codex_prompting_guide) | 找到几个路径后，用 `read_many(files)` 在一张审批卡上列出范围，一次回传全部片段。每个文件单独核对版本，单项失败时保留其他项。 |

其余差异主要影响高级检索与跨文件修改。Pi 的 `grep` 可使用正则表达式并附带上下文行。工作台按固定文本搜索，拿到行号后可用 `read_many` 获取多处上下文。OpenAI 的补丁接口可表达创建、更新、删除文件。工作台提供 `write` 及按单文件审批的多处 `edit`，本版优先缩短定位与阅读的往返。[Pi 的 grep 定义](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/grep.ts) · [OpenAI 补丁工具](https://developers.openai.com/api/docs/guides/tools-apply-patch)

## 实际验证

v0.4.0 在独立 Chrome 配置中连接了官方 Gemini 网页的游客聊天。两轮均从本地工作台输入「介绍下这个项目是做什么的？」和后续问题。使用 **每次批准** 时，确认了 Gemini 的 `context` 请求；使用 **只读批准** 时，项目概览随连接消息发出。两轮中，工作台都收到了与合成 README 相符的回答，解释了如何把温室苗盘的孔位坐标转换为夜间补光轮值表，追问也答出了「三角齿刻度」。[网页版操作](../extension/README.md)

打包后的工作台还在桌面和手机尺寸的浏览器中连接了本地测试对端，覆盖刷新后批准修改、拒绝写入、显示命令失败的退出码和输出，以及标记中断原因。[可复用工作台测试](../tests/chat-ui-smoke.cjs)

v0.3.0 的工具选择参考了 Pi。Pi 默认启用读取、命令执行、精确编辑和写入，也提供按文件名查找、按文本搜索和列目录。Local Desk 把这些能力用于普通 Gemini 聊天，另加 `context` 让第一次项目提问就能取得少量真实文件资料。定位实现时先用 `find`、`grep`，找到相应行后用 `read` 核对，用 `edit` 提交可审阅的改动。运行测试时，`run` 只接受用户登记的任务名，每个任务的程序和参数由本机配置。[Pi 内置工具](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/cli.md#tools) · [Pi 项目上下文实现](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/system-prompt.ts)

在隔离的桌面 Chrome 配置中，用合成项目在 Gemini 官方网页验证了「介绍下这个项目是做什么的？」。选「每次批准」后把问题随连接发送，Gemini 先请求项目概览，在本地批准后引用 README，说明项目给温室苗盘制定夜间补光计划。另一轮选「只读批准」，连接后直接在 Gemini 聊天里输入同一句话，模型从 README 答出了苗盘坐标和点灯顺序之间的关系。

Gemini Mac App 的临时聊天也完成了同一句首问的真机验证。工作台先连接冷柜巡检的合成项目，随后直接在 App 里提问，Gemini 说明了项目如何整理温度记录并生成异常巡检报告。[Mac 验证记录](mac-app.md#已验证的版本)

另一轮官方网页测试使用独立的合成代码项目及固定的 `check` 任务。选「全部允许」后，用户在 Gemini 中要求把默认值从 12 改为 18 并运行检查。模型依次调用 `grep`、`read`、`edit`、`run`。过程中在网页的登录邀请点了一次「以后再说」，扩展在原聊天继续回传。磁盘中的 `src/interval.py` 最终为 `DEFAULT_WINDOW = 18`，检查任务实际返回退出码 0，Gemini 在最终答复中报告了改动和检查结果。

v0.2.0 用真实 Gemini Mac App 临时聊天和合成项目验证了完整流程。在工作台设为「只读批准」后，模型先读取样例文件，自动获得结果，随后请求写入。核对磁盘确认审批前新文件尚未创建。批准一次后，文件内容与预期相符，模型也在原聊天中收到了第二次结果。

Chrome 扩展已在独立浏览器配置中的 Gemini 官方网页完成真实往返。Gemini 请求读取合成样例文件，工作台自动执行，文件内容随后出现在同一聊天的新消息中。另用本地聊天样例覆盖连续多轮、写入待批准、草稿保护、页面重新渲染和停止。目标企业租户和 Edge 的实际策略仍需在部署设备上确认。[可复用浏览器测试](../tests/extension-smoke.cjs)
