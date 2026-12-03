# Gemini Local Desk

给普通 Gemini 聊天配一个本地工作台。你可以让 Gemini 查阅项目文件、提出修改，或请求运行测试。工作台在浏览器里显示要访问的路径、写入差异和实际命令，等你确认后在本机执行。桌面 App 和网页版都可以使用已有的聊天账号。

主程序是一个约 20 KiB 的 Python 单文件包，只用标准库。使用时需要本机 Python 3.9 或更高版本及浏览器。Gemini 通过聊天文字提出请求，接入过程无需 API Key、Task 文件夹或 MCP 连接器。

[下载 v0.1.0](https://github.com/L3theEden/gemini-local-desk/releases/tag/v0.1.0) · [接入方式调研](docs/approach.md) · [可选网页扩展](extension/README.md)

## 在一个项目里试用

下载 [gemini-local-desk.pyz](https://github.com/L3theEden/gemini-local-desk/releases/download/v0.1.0/gemini-local-desk.pyz)，在下载目录打开终端。把下面的示例路径换成要处理的项目目录。

**macOS 或 Linux**

```sh
python3 gemini-local-desk.pyz "/path/to/project"
```

**Windows PowerShell**

```powershell
py -3 .\gemini-local-desk.pyz "C:\work\project"
```

浏览器会打开本次会话的工作台。如果选择了 `--no-browser` 或浏览器没有打开，复制终端打印的完整链接到本机浏览器。保留终端窗口，结束时按 Ctrl+C。

1. 点击 **复制工具说明**，在 Gemini 网页或桌面 App 的新聊天里发送。接着告诉它「先列出当前目录，看看有哪些文件」。
2. 把 Gemini 返回的 JSON 粘进工作台，点击 **预览请求**。可以直接复制聊天中的代码块，也可以粘贴包含单个代码块的回复。
3. 核对路径或命令后点 **确认执行**。点击 **复制结果**，发回原聊天。接下来可以要求「读取 README.md 并概括启动步骤」，或「把摘要写入 summary.md」。

![工作台中的文件修改预览](docs/workbench.png)

在同一个聊天中，工具说明只需发送一次。切换项目或更换任务配置时，重新启动工作台并开一段新聊天。

## 减少网页版的复制操作

从发布页下载并解压 [网页扩展](https://github.com/L3theEden/gemini-local-desk/releases/download/v0.1.0/gemini-local-desk-extension.zip)，在 Chrome 或 Edge 的扩展管理页加载解压后的目录。在本机工作台标签页点扩展图标并配对。回到 Gemini 网页，即可点扩展插入工具说明、把选中的请求送审，或把最近结果插入聊天草稿。发送由你操作。如果公司浏览器限制加载扩展，前面的复制流程也适用。[扩展操作说明](extension/README.md)

## 让 Gemini 运行项目命令

启动时用 `--tasks` 指定一份本机配置。默认任务列表为空。比如将下面的内容保存成项目目录之外的 `tasks.json`，即可允许 Gemini 查看 Git 工作区状态。需要本机已安装 Git。

```json
{
  "git-status": ["git", "--no-optional-locks", "status", "--short", "--branch"]
}
```

```sh
python3 gemini-local-desk.pyz "/path/to/project" --tasks "/path/to/tasks.json"
```

现在可以在聊天里说「运行 git-status，告诉我哪些文件还没提交」。要加入项目测试，可在配置中登记测试程序和固定参数。优先使用可执行程序的绝对路径，尤其是在 Windows 上。加载配置后重启工作台生效。[Git 任务示例](examples/tasks.json)

模型只选择任务名，工作台会显示实际参数。任务以启动者的系统权限运行，工作目录为选定项目；运行测试也会执行项目里的测试代码。只给信任的项目启用这类任务。

## 能力与边界

| 工具 | 范围 |
| --- | --- |
| `list` | 列出一层目录，最多返回 200 项；结果中标明是否截断。 |
| `read` | 读取 128 KiB 以内的 UTF-8 普通文件，支持按行分页。单次最多返回 32 KiB，结果包含下一页起始行或截断标记。 |
| `write` | 在已有目录中新建或替换 128 KiB 以内的 UTF-8 文本。先预览差异，确认时检查文件版本，再原子写入。 |
| `run` | 运行一个固定参数的命名任务。返回退出码、合并的标准输出与错误输出、超时和截断标记。默认上限为 30 秒、32 KiB 输出。 |

文件工具使用项目相对路径，过滤点开头的名称、常见密钥名称、链接和特殊文件。过滤基于名称，普通文件仍可能含有敏感内容。回传前可以查看并删减结果。发送进聊天的内容会由 Gemini 处理。

工作台仅监听 `127.0.0.1`。API 校验本机来源、主机地址和每次启动随机生成的令牌。预览有效期为五分钟，确认或取消后即失效。会话和审批保存在内存中。命令的系统权限独立于文件工具的路径检查。

## 从源码运行与扩展

```sh
git clone https://github.com/L3theEden/gemini-local-desk.git
cd gemini-local-desk
python3 -m localdesk "/path/to/project" --tasks examples/tasks.json
python3 -m unittest discover -s tests -v
python3 scripts/build.py
```

添加项目命令只需修改任务配置。新增工具时，在 [engine.py](localdesk/engine.py) 中实现预览和执行，更新 [聊天协议](localdesk/protocol.py) 中的参数说明，并补充边界测试。HTTP 接口、桌面 App 的文本流程和网页扩展共用这套实现。构建产物位于 `dist/`。项目使用 [MIT 许可证](LICENSE)。
