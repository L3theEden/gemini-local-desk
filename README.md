# Gemini Local Desk

## Give possibility an exit code.

![朱红纸带上留着燕形剪口，右侧一只同形的红燕正飞入墨黑的留白](docs/bench-of-proof.webp)

Gemini 说「应该能跑」，你回它一句「跑给我看」。工作台列出它准备执行的命令。你点 **确认执行**，退出码和输出就回到原聊天。测试要是红了，还可以让它顺着报错去读源码。

Gemini Local Desk 把你已经登录的 Gemini 官方网页或 Mac App 接到本机项目。企业账号只开放普通聊天，也能用这张工作台找代码、改文件、跑测试。

**[下载稳定版](https://github.com/L3theEden/gemini-local-desk/releases/latest)** · [Mac App 接入指南](docs/mac-app.md) · [网页扩展指南](extension/README.md)

## 打开一个项目

本机需要 Python 3.9 或更高版本，工作台只用标准库。在 Mac 上，解压启动包，双击 `选择项目并启动.command`，然后选中项目文件夹。[下载 Mac 启动包](https://github.com/L3theEden/gemini-local-desk/releases/latest/download/gemini-local-desk-mac.zip)

也可以把跨平台主程序下载到电脑，在下载目录打开终端，把命令里的示例路径换成自己的项目目录。[下载跨平台主程序](https://github.com/L3theEden/gemini-local-desk/releases/latest/download/gemini-local-desk.pyz)

| 系统 | 启动命令 |
| --- | --- |
| macOS 或 Linux | `python3 gemini-local-desk.pyz "/path/to/project"` |
| Windows PowerShell | `py -3 .\gemini-local-desk.pyz "C:\work\project"` |

浏览器会打开本机工作台。核对侧栏「当前项目」，保留启动终端。

## 接上 Gemini

### 用 Mac App

在 Gemini App 主窗口新建空白聊天。回到工作台，侧栏选 **Mac App**，在底部输入第一问并发送。如果系统询问权限，到「系统设置 → 隐私与安全性 → 辅助功能」允许启动工作台的终端或应用，然后重试。已有聊天可以用配对码接入。[Mac 配对与恢复](docs/mac-app.md)

### 用桌面 Chrome 或 Edge

1. 解压扩展包，在浏览器的扩展管理页开启开发者模式，选择 **加载已解压的扩展程序**，指向解压后的目录。[下载网页扩展](https://github.com/L3theEden/gemini-local-desk/releases/latest/download/gemini-local-desk-extension.zip)
2. 在这个浏览器里打开工作台，地址可以从启动终端复制。侧栏选 **网页版**，再点浏览器工具栏的扩展图标，选 **配对此工作台**。
3. 切到要用的 Gemini 官方聊天，再点扩展图标，选 **配对此聊天，返回工作台使用**。回到工作台就能发送第一问。

使用期间保持 Gemini 窗口或标签页打开。用完点 **断开连接**，在启动终端按 Ctrl+C 退出。

## 拿一份 README 试试

> README 里的启动命令和项目配置对得上吗？把两边对应的行找给我看。

把这句发到工作台底部的输入框。默认的 **每次批准** 连读文件也会先问你。如果文档写错了，接着说「只改启动命令那一行」。工作台会列出文件路径，用红绿两色标出改动，等你决定是否写回。[看一次 README 修改的审批画面](docs/workbench.png)

还可以让 Gemini 一次读几个文件，或先用问答卡问清楚你要哪种导出格式，再动手写。想把对话里的结论原样留在项目里，点回答下的 **保存为 .md**。[对话、问答卡与导出](docs/agent-chat.md)

## 哪些操作要确认

| 工具权限 | Gemini 可以直接做什么 |
| --- | --- |
| **每次批准**（默认） | 查看工具说明。实际读取、修改或运行命令前都要确认。 |
| **只读批准** | 查看项目概览、列目录、搜索和读文件。 |
| **读写批准** | 还可创建目录、新建和修改文件。 |
| **全部允许** | 还可运行你用 `--tasks` 配置的命名任务。临时命令按下列授权处理。 |

临时命令默认逐条批准。选 **全部允许** 后，已连接的聊天可以自动运行与当前项目白名单精确匹配的命令，命令全文和工作目录都要对得上。白名单初始为空。手动传递的临时命令始终逐条确认。[命令白名单](docs/reference.md#命令白名单)

**自动执行 Git 命令** 是独立开关，默认关闭。在「全部允许」下勾选后，已连接的聊天可以直接运行符合条件的单条 Git 命令或纯 Git `&&` 链，包括提交和推送。重启工作台后需要重新开启。[Git 自动执行范围](docs/reference.md#git-自动执行)

文件工具只访问选定的项目目录，会过滤隐藏名称、常见密钥名、链接和特殊文件。命令以启动工作台的系统用户身份运行，项目目录只是它的起点。

**自动连接会把读出的文件内容、命令输出等工具结果发回绑定的 Gemini 聊天。** 在允许自动读取的模式下，首问还会带上项目概览。需要挑选回传内容时，可断开自动连接，改用手动传递。[手动传递](extension/README.md#手动传递)

## 工具协议与排错

Mac App 和网页版在首次连接或重新配对时共用一份工具字段速查。之后你说「继续读下一页」，工作台就把这句话原样发给 Gemini。按行读文件用 `read` 的 `start` 和 `limit`，改一处或多处都用 `edit` 的 `edits` 数组。Gemini 可以用 `tool_help` 随时查参数和例子。[工具参考](docs/reference.md) · [提示词设计](docs/prompt-design.md)

自动连接还可以一次提交 2 至 8 项互不依赖的查询或命令。工作台逐项检查权限，整批结果一次发回。即使输出太长而被截短，命令回执里仍保留实际的退出码。[批量请求与回执](docs/batch-tool-requests.md)

升级到 1.12.0 后，重新配对现有聊天或连接一条新聊天，让 Gemini 收到新版工具说明。网页版沿用 1.3.3 扩展。连接中断时，先回原聊天核对最后一条消息，再决定是否重发。侧栏的 **导出诊断信息** 会保存一份 JSON，列出版本、连接状态和出错阶段。[诊断记录](docs/agent-chat.md#导出诊断信息)

[源码运行与开发](docs/reference.md#从源码运行与扩展) · [接入方式调研](docs/approach.md) · [MIT 许可证](LICENSE)
