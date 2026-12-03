# Gemini Local Desk

在 Gemini Mac App 或网页里照常提问，让它读取项目、修改文件、运行命名任务。连接一次后，工具说明、请求和结果会在工作台与那段聊天之间自动传递。

主程序是一个 Python 单文件包，使用 Python 3.9+ 和系统标准库。Mac App 通过 macOS 辅助功能连接，网页版通过可选扩展连接。两种方式都使用普通聊天和已有账号。

[下载 v0.2.0](https://github.com/L3theEden/gemini-local-desk/releases/tag/v0.2.0) · [Mac App 使用说明](docs/mac-app.md) · [网页扩展](extension/README.md) · [接入方式调研](docs/approach.md)

## 在一个项目里试用

下载 [gemini-local-desk.pyz](https://github.com/L3theEden/gemini-local-desk/releases/download/v0.2.0/gemini-local-desk.pyz)，在下载目录打开终端。把下面的示例路径换成要处理的项目目录。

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

1. 在 Gemini Mac App 主窗口新建一个空白聊天。回到工作台，选定 **本次会话的批准方式**，点 **连接 Gemini Mac App**。
2. 第一次使用时，macOS 需要允许启动工作台的终端使用「辅助功能」。如果工作台提示缺少权限，在「系统设置 → 隐私与安全性 → 辅助功能」中开启相应终端，再连接。[Apple 设置说明](https://support.apple.com/zh-cn/guide/mac-help/mh43185/mac)
3. 在已连接的 Gemini 聊天里说「请读 README.md，把启动步骤写入 summary.md」。选 **只读批准** 时，读取和结果回传自动完成，写入会在工作台显示差异，点一次 **确认执行** 或 **拒绝** 即可。选 **读写批准** 时，这两步都可以在聊天中连续完成。

连接会绑定当前聊天。使用期间保持终端和该聊天窗口打开。需要人工批准时，工作台标签页会显示「待批准」，也可在连接后勾选桌面提醒。结束时点 **停止自动连接**，或在终端按 Ctrl+C。[Mac App 连接详情](docs/mac-app.md)

![工作台中的批准方式和写入预览](docs/workbench.png)

### 使用 Gemini 网页

下载并解压 [v0.2.0 网页扩展](https://github.com/L3theEden/gemini-local-desk/releases/download/v0.2.0/gemini-local-desk-extension.zip)，在桌面 Chrome 或 Edge 加载解压后的扩展目录。先在工作台标签页点扩展并配对，再到 Gemini 聊天页点 **连接并自动发送工具说明**。保留两个标签页，后续操作和结果会自动往返。[扩展安装与操作说明](extension/README.md)

### 四种批准方式

| 工作台设置 | 自动执行 | 仍需本次确认 |
| --- | --- | --- |
| 每次批准（启动默认） | 无 | 列目录、读、写、运行任务 |
| 只读批准 | 列目录、读文件 | 写文件、运行任务 |
| 读写批准 | 列目录、读写文件 | 运行任务 |
| 全部允许 | 列目录、读写文件、已配置的命名任务 | 无 |

设置只在本次工作台进程中生效。在工作台可随时更改，新的设置适用于新请求，屏幕上已有的待审请求仍按原决定处理。需要手动传递特定消息时，停止自动连接后展开 **手动传递请求**。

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

现在可以在聊天里说「运行 git-status，告诉我哪些文件还没提交」。要加入项目测试，可在配置中登记测试程序和固定参数。优先使用可执行程序的绝对路径，尤其是在 Windows 上。修改配置后重启工作台即可生效。[Git 任务示例](examples/tasks.json)

模型只选择任务名。需要批准时，工作台显示实际程序和固定参数。任务以启动者的系统权限运行，工作目录为选定项目；运行测试也会执行项目里的测试代码。只给信任的项目启用这类任务。

## 能力与边界

| 工具 | 范围 |
| --- | --- |
| `list` | 列出一层目录，最多返回 200 项；结果中标明是否截断。 |
| `read` | 读取 128 KiB 以内的 UTF-8 普通文件，支持按行分页。单次最多返回 32 KiB，结果包含下一页起始行或截断标记。 |
| `write` | 在已有目录中新建或替换 128 KiB 以内的 UTF-8 文本。需要批准时显示差异，写入前检查文件版本，再原子替换。 |
| `run` | 运行一个固定参数的命名任务。返回退出码、合并的标准输出与错误输出、超时和截断标记。默认上限为 30 秒、32 KiB 输出。 |

文件工具使用项目相对路径，过滤点开头的名称、常见密钥名称、链接和特殊文件。过滤基于名称，普通文件仍可能含有敏感内容。自动连接会把工具结果发给绑定的 Gemini 聊天。若需逐字挑选回传内容，可选手动传递。

工作台仅监听 `127.0.0.1`。API 校验本机来源、主机地址和每次启动随机生成的令牌。预览有效期为五分钟，确认或取消后即失效。会话和审批保存在内存中。命令的系统权限独立于文件工具的路径检查。

## 从源码运行与扩展

```sh
git clone https://github.com/L3theEden/gemini-local-desk.git
cd gemini-local-desk
python3 -m localdesk "/path/to/project" --tasks examples/tasks.json
python3 -m unittest discover -s tests -v
python3 scripts/build.py
```

添加项目命令只需修改任务配置。新增工具时，在 [批准策略](localdesk/relay.py) 中指定哪些模式允许自动执行，在 [engine.py](localdesk/engine.py) 中实现预览和执行，更新 [聊天协议](localdesk/protocol.py) 中的参数说明，并补充边界测试。HTTP 接口、桌面 App 的文本流程和网页扩展共用这套实现。构建产物位于 `dist/`。项目使用 [MIT 许可证](LICENSE)。
