# Gemini Local Desk

在本机网页里和 Gemini 聊项目。在同一页提问、追问、看回答，展开工具的执行结果，或在写入文件前核对差异。模型使用你绑定的 Gemini 官方网页或 Mac App 中的普通聊天。

主程序是一个 Python 单文件包，使用 Python 3.9+ 和系统标准库。Mac App 通过 macOS 辅助功能连接，网页版通过可选扩展连接。两种方式都使用普通聊天和已有账号。

[稳定版下载](https://github.com/L3theEden/gemini-local-desk/releases/latest) · [通往 1.0 的版本与验收记录](docs/1.0.md) · [网页对话和异常处理](docs/agent-chat.md) · [Mac App 使用说明](docs/mac-app.md) · [网页扩展](extension/README.md) · [接入方式调研](docs/approach.md)

## 在一个项目里试用

**在 Mac 上双击启动**

下载并解压 [Mac 工作台](https://github.com/L3theEden/gemini-local-desk/releases/latest/download/gemini-local-desk-mac.zip)，双击 `选择项目并启动.command`，在弹出的窗口选择你想让 Gemini 介绍的项目文件夹。在工作台的工作区设置中可核对目录。需要本机已安装 Python 3.9 或更高版本。

也可以下载 [gemini-local-desk.pyz](https://github.com/L3theEden/gemini-local-desk/releases/latest/download/gemini-local-desk.pyz)，在下载目录打开终端。把下面的示例路径换成要处理的项目目录。

**macOS 或 Linux**

```sh
python3 gemini-local-desk.pyz "/path/to/project"
```

**Windows PowerShell**

```powershell
py -3 .\gemini-local-desk.pyz "C:\work\project"
```

浏览器会打开本次会话的工作台。如果选择了 `--no-browser` 或浏览器没有打开，复制终端打印的完整链接到本机浏览器。保留终端窗口，结束时按 Ctrl+C。

### 使用 Gemini Mac App

1. 在 Gemini Mac App 主窗口新建空白聊天。在工作台侧栏选择 **Mac App** 和本次的工具权限。
2. 第一次使用时，macOS 需要允许启动工作台的终端使用「辅助功能」。如果工作台提示缺少权限，在「系统设置 → 隐私与安全性 → 辅助功能」中开启相应终端，再连接。[Apple 设置说明](https://support.apple.com/zh-cn/guide/mac-help/mh43185/mac)
3. 在本地工作台底部输入 **「介绍下这个项目是做什么的？」** 并发送。工作台会连接这个空白聊天，并在同一页显示回答。默认的 **每次批准** 会在 Gemini 请求项目概览时请你确认。选 **只读批准** 时，首条连接消息就会携带根目录清单和 README 摘录。
4. 可以接着问「把启动步骤写入 summary.md」。选 **只读批准** 时，写入前会显示差异，点 **确认执行** 或 **拒绝** 即可。

连接会绑定当前聊天。使用期间保持终端和该聊天窗口打开。需要人工批准时，工作台标签页会显示「待批准」，也可在连接后勾选桌面提醒。结束时点 **断开连接**，或在终端按 Ctrl+C。[Mac App 连接详情](docs/mac-app.md)

![在项目对话中查看 Gemini 的回答和本机工具操作](docs/workbench.png)

### 使用 Gemini 网页

下载并解压 [网页扩展](https://github.com/L3theEden/gemini-local-desk/releases/latest/download/gemini-local-desk-extension.zip)，在桌面 Chrome 或 Edge 加载解压后的扩展目录。首次使用时，分别在本机工作台和目标 Gemini 聊天页打开扩展，按提示配对这两个标签页。回到工作台选择 **网页版**，输入要问的问题并发送。后续的提问、回答、审批和工具结果都可以在工作台处理。保留绑定的 Gemini 标签页。[扩展安装与操作说明](extension/README.md)

### 让 Gemini 先问再做

例如，在已连接的聊天中说「帮我设计一个数据导出功能。请用 `ask_user` 先让我单选导出格式，再多选需要的字段，答完后再给方案。」

工作台会在对话中展示问题。你可以选已有答案、写自己的答案，也可以为选项补充说明。逐题作答后，在核对页检查全部答案，也可以返回修改。提交后，整组答案一起回到同一个 Gemini 聊天，模型据此继续。无论选择哪种工具权限，问答卡都会等你作答。[多题问答示例与设计依据](docs/agent-chat.md#多题问答)

### 四种批准方式

| 工作台设置 | 自动执行 | 仍需本次确认 |
| --- | --- | --- |
| 每次批准（启动默认） | 无 | 每项操作 |
| 只读批准 | 项目概览、列目录、查找、搜索、读文件 | 局部编辑、写文件、创建目录、运行任务、临时命令 |
| 读写批准 | 全部文件和目录工具 | 运行任务、临时命令 |
| 全部允许 | 全部文件和目录工具、已配置的命名任务 | 每条临时命令 |

设置只在本次工作台进程中生效。在工作台可随时更改，新的设置适用于新请求，屏幕上已有的待审请求仍按原决定处理。需要手动传递特定消息时，停止自动连接后展开 **手动传递**。

如果 Gemini 回复「我只是个语言模型」，可以在同一输入框明确指定文件，例如「请通过工作台读取 README.md，然后介绍这个项目」。也可以停止连接，展开 **手动传递**，点 **准备项目介绍**。按当前模式确认读取后，点 **复制普通提问**，把带有文件资料的问题粘到 Gemini。

如果 Gemini 列目录时只回复 `{"path":"."}`，点回复下的 **在本机查看目录**。工作台优先展开这一轮已取得的同路径清单；尚未读取时，按当前工具权限读取一次，只在本机展示。目录卡会标明已列出的数量，分别显示文件与子目录。点 **其余 N 项** 可继续查看。

## 让 Gemini 运行项目命令

可以直接说「请提出一条命令运行这个项目的测试，等我确认」。工作台会展示完整命令、解释器、工作目录和执行时限。点确认才会启动，也可以拒绝。运行中可以中止，结束后可以看退出码和输出。每次新提议都需要重新确认，包括使用「全部允许」时。较慢的测试可以在提问时说明「预计耗时两分钟，请申请 120 秒」。

常用的固定命令可以登记为命名任务。启动时用 `--tasks` 指定配置，默认任务列表为空。例如，把下面的内容保存为项目目录之外的 `tasks.json`，即可让 Gemini 按任务名查看 Git 工作区状态。

```json
{
  "git-status": ["git", "--no-optional-locks", "status", "--short", "--branch"]
}
```

```sh
python3 gemini-local-desk.pyz "/path/to/project" --tasks "/path/to/tasks.json"
```

现在可以在聊天里说「运行 git-status，告诉我哪些文件还没提交」。要加入项目测试，可在配置中登记测试程序和固定参数。优先使用可执行程序的绝对路径，尤其是在 Windows 上。修改配置后重启工作台即可生效。[Git 任务示例](examples/tasks.json)

命名任务使用固定的程序和参数。临时命令使用本机系统 Shell，可使用管道、重定向和程序参数。两种命令都以启动工作台的系统用户权限运行。项目目录是命令的起始位置，命令调用的程序仍能访问该账户有权限的其他资源。

## 能力与边界

| 工具 | 范围 |
| --- | --- |
| `ask_user` | 一次提出 1 至 4 个澄清问题。每题提供 2 至 5 个选项，支持单选、多选和自定义文本，由用户核对后统一提交。 |
| `context` | 读取根目录至多 32 项和一份 README 摘录（前 32 行，最多 3 KiB）。无可用 README 时，从 package.json、pyproject.toml、Cargo.toml 或 setup.cfg 中提取一份项目名称和描述。 |
| `list` | 列出指定目录这一层的文件和子目录，最多返回 200 项。批准后，工作台直接展示条目；展开清单可查看更多。只有隐藏项或受保护项时，会提示没有可见条目。 |
| `find` | 用 `*.py`、`src/**/*.ts` 等 glob 按路径查找项目中的文件和目录。 |
| `grep` | 搜索固定文本，返回文件、行号、列号及匹配行摘录。可限制目录或文件类型、忽略大小写并翻页。 |
| `read` | 按行读取至多 128 KiB 的 UTF-8 普通文件，也可用 `offset_bytes` 分段读取至多 8 MiB 的文件。每页至多 32 KiB；长行可按返回的 `next_offset_bytes` 继续读取。 |
| `edit` | 精确替换一处原文，或提交 1 至 32 处同文件修改，一次核对差异、一次写入。所有片段均匹配同一份原文，片段缺失、重复或有重叠时整组退回。可以在聊天里用普通换行编辑 Windows CRLF 文本，写回时保留 CRLF。原文未匹配、匹配多处或审批后文件已变化时，会返回原因供核对。 |
| `mkdir` | 在已有的父目录下建一级目录。可以接着用 `write` 创建文件。 |
| `write` | 在已有目录中新建或替换 128 KiB 以内的 UTF-8 文本。需要批准时显示差异，写入前检查文件版本，再原子替换。 |
| `command` | 提出一条临时 Shell 命令，可指定项目内的工作目录。每条都须确认，支持用户中止。默认时限 30 秒，可用 `timeout_seconds` 申请 1 至 600 秒。最多保留 32 KiB 输出末尾。 |
| `run` | 运行一个固定参数的命名任务。时限为 30 秒，持续读取标准输出和错误输出。日志过长时保留末尾 32 KiB、截断标记和实际退出码。 |

文件工具使用项目相对路径，过滤点开头的名称、常见密钥名称、链接和特殊文件。过滤基于名称，普通文件仍可能含有敏感内容。自动连接会把工具结果发给绑定的 Gemini 聊天。若需逐字挑选回传内容，可选手动传递。

按名称查找和内容搜索默认略过 `node_modules`、`__pycache__`、`target`、`build`、`dist` 和 `vendor` 的内部文件。需要查看其中一个目录时，可把它指定为搜索起点。结果中的 `next_offset` 给出下一页的位置。`scan_truncated` 表示扫描触及上限，可以缩小搜索范围后继续。

例如，项目配置了名为 `check` 的任务后，可以在同一聊天说「找到默认值 12 的实现，把它改成 18，运行 check，告诉我改了哪一行、检查是否通过」。模型可以先搜索、读到具体实现，提交一处可审阅的修改，再按实际命令输出汇报结果。

工作台仅监听 `127.0.0.1`。API 校验本机来源、主机地址和每次启动随机生成的令牌。文件和命令的操作预览有效期为五分钟，问答卡有效期为三十分钟。会话和审批保存在内存中。命令的系统权限独立于文件工具的路径检查。

## 从源码运行与扩展

```sh
git clone https://github.com/L3theEden/gemini-local-desk.git
cd gemini-local-desk
python3 -m localdesk "/path/to/project" --tasks examples/tasks.json
python3 -m unittest discover -s tests -v
python3 scripts/build.py
```

添加项目命令只需修改任务配置。新增工具时，在 [批准策略](localdesk/relay.py) 中指定哪些模式允许自动执行，在 [engine.py](localdesk/engine.py) 中实现预览和执行，更新 [聊天协议](localdesk/protocol.py) 中的参数说明，并补充边界测试。HTTP 接口、桌面 App 的文本流程和网页扩展共用这套实现。构建产物位于 `dist/`。项目使用 [MIT 许可证](LICENSE)。
