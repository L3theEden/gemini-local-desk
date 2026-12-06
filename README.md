# Gemini Local Desk

## Give possibility an exit code.

![朱红纸带上留着燕形剪口，右侧一只同形的红燕正飞入墨黑的留白](docs/bench-of-proof.webp)

Gemini 说「应该能跑」，你回它一句「跑给我看」。工作台列出它准备执行的命令与差异，你点 **确认执行**，真实退出码、耗时与输出就会回到原聊天；测试红了，一键把报错发回 Gemini 顺着源码追查。

Gemini Local Desk 零 API Key、零第三方运行依赖，把你已经登录的 **Gemini 官方 Mac App**（首选）或 **桌面网页版**安全接入本机项目目录。哪怕企业账号只开放普通聊天，也能在这张「验真工作台」上检索代码、审阅改文件、实时跑测试。

**[下载稳定版](https://github.com/L3theEden/gemini-local-desk/releases/latest)** · [Mac App 接入指南](docs/mac-app.md) · [网页扩展指南](extension/README.md) · [完整工具与运行参考](docs/reference.md)

2.3.0 提供命令实时输出、状态推送和聊天识别修复；网页版请同时更新至扩展 1.5.0。[本版变化与范围](docs/v2.3-release.md)

---

## 快速开始（macOS 推荐）

本机仅需 Python 3.9+（仅用标准库）。推荐优先配合 **Gemini Mac App** 使用，其次支持 **Chrome / Edge 网页扩展**。

### 方式一：Mac 启动包 + Gemini Mac App（推荐）

1. 下载并解压 [Mac 启动包](https://github.com/L3theEden/gemini-local-desk/releases/latest/download/gemini-local-desk-mac.zip)，双击 `选择项目并启动.command` 选择项目。启动器会自动探测 Homebrew / 系统 Python 3.9+，文件夹选择器默认定位到上次项目的父目录；在终端运行脚本时，也可直接传入项目路径。
2. 浏览器自动打开本机工作台（使用 30 秒单次启动跳转，不把长期令牌留在进程参数中；也可随时从终端复制完整链接）。
3. 在官方 **Gemini Mac App** 主窗口新建空白聊天。回到工作台，点击顶栏连接状态，选择 **Mac App**，在底部输入框发出第一问即可。
   - 首次连接若系统提示权限，前往「系统设置 → 隐私与安全性 → 辅助功能」允许启动工作台的终端或应用后重试；已有聊天可用 **配对码** 接入。[Mac App 接入与排错](docs/mac-app.md)

### 方式二：搭配桌面 Chrome / Edge 网页扩展

1. 下载并解压 [网页扩展包](https://github.com/L3theEden/gemini-local-desk/releases/latest/download/gemini-local-desk-extension.zip)，在浏览器扩展管理页开启「开发者模式」→ **加载已解压的扩展程序**，选择解压目录。
2. 启动本机工作台并在同一浏览器打开，工作台会自动向扩展登记。
3. 切到要用的 Gemini 官方聊天（支持普通 `/app` 与 `/gem` 聊天），点扩展图标 → **绑定当前 Gemini 聊天并返回工作台**，回到工作台即可开始提问。[网页扩展说明](extension/README.md)

### 命令行启动（macOS / Linux / Windows）

也可直接下载跨平台单文件主程序 [gemini-local-desk.pyz](https://github.com/L3theEden/gemini-local-desk/releases/latest/download/gemini-local-desk.pyz)：

```sh
# macOS / Linux
python3 gemini-local-desk.pyz "/path/to/project"
```

```powershell
# Windows PowerShell
py -3 .\gemini-local-desk.pyz "C:\work\project"
```

使用期间保持启动终端与绑定的 Gemini 窗口/标签页打开；结束时在工作台点 **断开连接**，在终端按 `Ctrl+C` 退出。

---

## 30 秒上手体验

在工作台底部输入框试试这句：

> README 里的启动命令和项目配置对得上吗？把两边对应的行找给我看。

新项目默认 **只读**，工作台会自动放行检索与读文件；想每次读取也先确认，可切到 **询问**。确认发现不一致后，接着说「只改启动命令那一行」，工作台会呈现带真实行号和字符级高亮的红绿 Diff，等你拍板写入。[查看 README 修改审批画面](docs/workbench.png)

日常高频顺手功能：
- **`@` 精准引用**：输入 `@` 模糊搜索并挂载最多 5 个项目文件或目录（不误伤正文里的 `@dataclass`、`@Override` 等代码注解）。
- **实时命令流与耗时印章**：命令运行期间实时滚动展示 stdout/stderr 与运行秒数，支持请求中止；结束后落印真实退出码与耗时。失败命令支持一键填入追查提示发回 Gemini。
- **一键回退与冲突核对**：每次写入、编辑、移动或删除自动保存内存快照（32 MiB 预算，撤销即释放配额），支持单步回退或整轮逆序撤销；外部编辑器改过的文件会先展示冲突差异再二次确认。
- **长对话压缩续接（Handoff）**：支持从当前对话或**任意历史只读会话**发起续接，携带本机核实的读写路径、变更统计、最后命令退出码与上一场助手关键结论，无缝切入新的空白聊天。
- **偏航回复一键救回**：长对话中若 Gemini 在工具 JSON 前后多写了说明文字，回复下方会自动出现 **按工具请求预览**，一键拉回审批流而不必打字催促重发。
- **导出与复用**：代码块支持一键 **复制代码**；整条回复支持富文本 **复制**（粘贴至 Google 文档/飞书/Notion 保留表格）或 **保存为 .md**；已完成命令可在本机 **重跑**（始终走人工审批）。

---

## 权限挡位与安全边界

工作台采用「**底部定挡位、右侧管规则**」的清晰分层：

| 工具权限 | 自动放行范围 | 人工审批范围 |
| :--- | :--- | :--- |
| **询问** | 仅查看 `tool_help` 说明 | 所有文件读取、修改与命令 |
| **只读**（新项目默认） | 项目概览、列目录、搜索、读文件（含首轮项目规范摘录） | 一切写入、编辑、移动、删除与命令 |
| **读写** | 读、新建、编辑、移动文件（每次落盘前均建快照） | 文件删除（`remove`）与所有命令 |
| **全自动** | 可恢复的文件操作 + 命中白名单或 Git 授权的纯命令 | 未命中授权的临时命令、混入非 Git 的 Shell 链、以及所有手动传递/重跑命令 |

- **受信任命令与自动发现**：左下角 **命令白名单** 集中管理精确命令与工作目录，自动扫描 `AGENTS.md`、`package.json`、`pyproject.toml`、`Makefile`、`justfile`、`Cargo.toml`、`go.mod` 生成项目推荐，一键信任落盘。
- **分层 Git 自动执行**（仅在「全自动」生效，重启或切项目自动关闭）：
  - **自动只读检查（`read`）**：放行纯只读 Git 查询（`status`、`diff`、`log`、`show`、`branch` 列表等），严防 `--no-index`、`git config --file` 等越界读取。
  - **允许写入与远端操作（`write`）**：尊重勾选放开常用纯 Git 写入、变基、提交、远端同步及仓库钩子，避免高频 Git 审批疲劳；混入非 Git Shell 指令（如 `&& rm`）仍弹审批卡。
- **文件边界与隐私**：
  - 文件工具严格限定在选定工作区内，支持 512 KiB 以内文本编辑/写入与 8 MiB 以内分页读取；放开 `.github/`、`.gitignore`、`.editorconfig`、`.eslintrc*`、`.prettierrc*`、`.vscode` 等常见工程配置文件，同时始终严封 `.env*`、`.git/`、`.ssh/`、软链接与常见密钥凭据名。
  - 本机 API 仅监听 `127.0.0.1`，校验 `Host`、`Origin` 与会话令牌，配合实时 SSE 推送（`/api/events`）低延迟同步状态；历史会话以 `0600` 权限私有保存在 `~/.gemini-local-desk`。
  - **自动连接会把读出的文件内容与命令输出回传给绑定的 Gemini 聊天。** 需要逐字挑选回传内容时，可断开自动连接，从左下角 **故障恢复与诊断** 使用 **手动传递**。

---

## 文档导航

- **使用指南**：[Mac App 接入与排错](docs/mac-app.md) · [网页扩展指南](extension/README.md) · [对话、问答卡与导出](docs/agent-chat.md)
- **工具与协议**：[完整工具与运行参考](docs/reference.md) · [批量工具请求](docs/batch-tool-requests.md) · [提示词与工具协议设计](docs/prompt-design.md)
- **设计与开发**：[验真工作台 UI 落地与快捷键](docs/ui-implementation.md) · [开发指南（AGENTS.md）](AGENTS.md) · [v2.3 macOS 体验增强路线](docs/v2.3-dev-guide.md) · [下一代架构定义（v3.0）](docs/next-gen/README.md) · [MIT 许可证](LICENSE)
