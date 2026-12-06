# 两层协同协议与从 v2.3 到 v3.0 的演进蓝图

> 本文档定义 `Chat-to-Token` 与 `Proof Harness` 之间的标准接口契约、桥接感知扩展头（`X-C2T-*`），以及如何从当前 `Gemini Local Desk v2.3` 代码库**平滑、零推倒重写**地演进到 `v3.0` 双层架构。

---

## 1. 两层边界、运行拓扑与通信契约

### 1.0 三种部署拓扑（同一架构，按需切换）

| 拓扑模式 | 进程形态 | 适用人群 | 通信方式 |
| :--- | :--- | :--- | :--- |
| **Mode A：一键整合（默认）** | 单进程内联 `Proof Harness` + `Chat-to-Token`（可选开启 `/v1/*` 端口） | 普通 macOS 用户，双击启动零配置 | 进程内直调 `ModelProvider`（零额外端口与序列化损耗） |
| **Mode B：拆分解耦网关** | `c2t serve`（独立端口） + `Proof Harness` 或第三方 Agent（Pi/OpenCode/Cline） | 极客与多工具协同用户 | `127.0.0.1` 标准 HTTP/SSE + Bearer Token + `X-C2T-*` |
| **Mode C：商业 API 直连** | 仅运行 `Proof Harness`，Provider 指向官方 Gemini / OpenAI / Anthropic API | 已有企业 API Key 或高并发重构场景 | 标准商业 HTTPS API（`Bridge-Aware` 自动切换为原生并行模式） |

### 1.1 标准面：零魔改兼容主流生态

`Chat-to-Token` 默认暴露标准 OpenAI Chat Completions 契约，任何外部客户端只需设置 `OPENAI_BASE_URL=http://127.0.0.1:<port>/v1` 与 `OPENAI_API_KEY=<local_token>` 即可直接工作：

- **请求映射**：
  - `model` → 映射到底层绑定的通道（如 `gemini-mac-app`、`gemini-web`）
  - `messages[]` → 经由 Prefix Diff 计算增量消息并写入绑定聊天
  - `tools[]` → 首次握手编译为紧凑协议并缓存，超配额工具转入网关内置 `c2t_tool_help`
- **响应映射**：
  - 自然语言回复 → `choices[0].message.content`（`finish_reason: "stop"`）
  - 单个或批量工具 JSON → `choices[0].message.tool_calls[]`（`finish_reason: "tool_calls"`）
  - 流式 `stream: true` → 按真实可见进展输出 SSE chunk（`delta.content` 仅发已确认非工具的自然语言片段，避免把半截 JSON 漏给上层解析器）

### 1.2 桥接感知扩展面（`X-C2T-*`）

当上层是官方配套的 **Proof Harness** 时，可通过标准 HTTP Header 与 SSE 事件解锁 1+1 > 2 的深度协同（第三方客户端忽略这些 Header 仍完全可用）：

| 方向 | Header / 字段 | 语义 |
| :--- | :--- | :--- |
| 请求头 | `X-C2T-Session: <id>` | 显式绑定本机逻辑会话与底层聊天锚点，避免哈希误判 |
| 请求头 | `X-C2T-Idempotency-Key: <msg_id>` | 同消息重试保证底层聊天至多点击一次发送 |
| 请求头 | `X-C2T-Batch-Mode: preferred` | 告知网关启用 2–8 项批量工具数组提示与聚合回传 |
| 响应头 | `X-C2T-Channel: mac-ax \| browser-ext \| native-api` | 告知 Harness 当前实际承接推理的底层通道 |
| 响应头 | `X-C2T-Context-Pressure: low \| medium \| high` | 传递估算上下文水位，驱动 UI 提示「压缩续接」 |
| 响应头 | `X-C2T-Repair-Count: 0..2` | 告知本轮网关自动格式纠错次数，用于诊断与漂移预警 |
| 响应扩展字段 | `x_c2t_embedded_tool_candidate` | 若模型偏航输出「说明 + 单个工具 JSON 块」，透出候选文本供 UI 渲染「按工具请求预览」 |

---

## 2. 典型端到端时序（Mac App 场景）

```text
用户（Bench of Proof UI）     Proof Harness              Chat-to-Token            Gemini Mac App
        │                          │                           │                         │
        │── 提问 + @README.md ────▶│                           │                         │
        │                          │── 本地预读 README.md       │                         │
        │                          │── POST /v1/chat/completions                         │
        │                          │   (X-C2T-Session, tools)─▶│                         │
        │                          │                           │── Prefix Diff: 首轮      │
        │                          │                           │── 编译协议 + 发送 ──────▶│
        │◀── SSE: waiting_reply ───│◀── SSE: phase=generating ─│                         │
        │                          │                           │◀── AX 读取稳定回复 ──────│
        │                          │                           │── Codec 解析为           │
        │                          │                           │   tool_calls[read,cmd]  │
        │                          │◀── finish_reason=tool_calls                         │
        │                          │── read 自动执行（只读档）   │                         │
        │◀── 展示 command 审批卡 ──│                           │                         │
        │── 点「确认执行」 ───────▶│                           │                         │
        │◀── SSE: 实时 stdout/耗时 ─│── 运行子进程并落印退出码    │                         │
        │                          │── POST /v1/chat/completions                         │
        │                          │   (追加 2 条 tool 消息)──▶│                         │
        │                          │                           │── Prefix Diff: 仅增量    │
        │                          │                           │── 聚合 {"results":[...]} │
        │                          │                           │── 发送回执 ─────────────▶│
        │                          │                           │◀── 最终自然语言回答 ─────│
        │◀── 渲染结论 + 退出码账本 ─│◀── finish_reason=stop ───│                         │
```

---

## 3. 从当前 v2.3 代码库到 v3.0 的平滑演进路线

当前仓库的模块边界已经具备极好的拆分基础，**不需要推倒重写**，建议按 4 个可独立发布、持续可用的里程碑渐进拆分：

### 模块归属映射表（现有代码 → 下一代归属）

| 现有 `v2.3` 模块 | 未来归属 | 复用与改造方向 |
| :--- | :--- | :--- |
| `localdesk/mac_ax.py`、`mac_chat.py`、`desktop.py` | **Chat-to-Token** (`c2t/drivers/mac_ax/`) | 直接作为 `mac-ax` 主力驱动，补齐持久化聊天指纹与重连状态机 |
| `extension/`（`watcher.js`、`worker.js`、`pages.js`） | **Chat-to-Token** (`c2t/drivers/browser_ext/`) | 直接作为 `browser-ext` 驱动，对接网关本地端点而非强绑定工作台 DOM |
| `localdesk/protocol.py`、`tool_contract.py` | **Chat-to-Token** (`c2t/codec/`) | 通用化为任意 `tools[]` JSON Schema 的编译/解析/自愈编解码器 |
| `localdesk/engine.py`、`search.py`、`checkpoints.py` | **Proof Harness** (`harness/engine/`) | 保留安全边界与实时命令流，将快照从纯内存升级为私有磁盘对象库 |
| `localdesk/allowlist.py`、`git_command.py`、`discovery.py` | **Proof Harness** (`harness/policy/`) | 完整保留两档 Git 策略、精确命令白名单与多语言项目推荐 |
| `localdesk/workspaces.py`、`handoff.py`、`attachments.py`、`context.py` | **Proof Harness** (`harness/context/`) | 演化为确定性上下文装配器 + 跨 Provider 增量 JSONL 账本 |
| `localdesk/static/`（验真工作台 UI） | **Proof Harness UI** | 保留 Bench of Proof 设计系统，新增 Provider 选择器与上下文水位指示 |

### Phase 1 进程内 `ModelProvider` 抽象契约草案（零重写起点）

在 Phase 1（v2.4）中，先在当前仓库内引入如下纯标准库抽象，把 `localdesk/server.py` 与具体桥接实现彻底解耦：

```python
@dataclass(frozen=True)
class ProviderCapabilities:
    kind: Literal["chat-to-token", "native-api"]
    channel: str                  # "mac-ax" | "browser-ext" | "openai" | "anthropic" | "gemini"
    prefer_batch_tools: bool      # True -> Harness 引导 2-8 项批量与 read.files
    deferred_tools_only: bool     # True -> Skills/MCP 强制按需加载
    native_token_stream: bool     # False -> UI 展示真实阶段而非伪造打字机流
    supports_rollover: bool       # True -> 支持上下文高压一键滚切新聊天

@dataclass(frozen=True)
class TurnRequest:
    session_id: str
    idempotency_key: str
    messages: tuple[dict[str, Any], ...]
    tools: tuple[dict[str, Any], ...]
    batch_mode: Literal["preferred", "allowed", "off"]

@dataclass(frozen=True)
class TurnResponse:
    content: str | None
    tool_calls: tuple[dict[str, Any], ...]
    finish_reason: Literal["stop", "tool_calls", "blocked", "uncertain"]
    context_pressure: Literal["low", "medium", "high"]
    repair_count: int = 0
    embedded_tool_candidate: str | None = None
    error_code: str | None = None
```

通过这一层边界，现有 `DesktopBridge` + `protocol.py` 可以原封不动封装为 `InProcessChatToTokenProvider`，而上层工作台循环、审批、快照、UI 和 376+ 单测全部平滑过桥。

### 四阶段渐进落地计划与验证矩阵

| 阶段 | 目标里程碑 | 关键交付与验证标准 | 必跑验证矩阵 |
| :--- | :--- | :--- | :--- |
| **Phase 1：进程内接口抽离**（v2.4） | 在当前仓库内部抽离 `ModelProvider` 抽象接口 | `Proof Harness` 的主循环不再直接调用 `DesktopBridge` / `protocol.py` 细节，而是通过内存态 `ChatToTokenProvider` 与 `NativeApiProvider` 通信；所有现有单测与 Chrome 回归 100% 绿灯。 | `unittest` 全量 + `build.py` + `smoke_release.py` + 8 组 Chrome 冒烟 |
| **Phase 2：独立 `Chat-to-Token` 本地网关**（v3.0-alpha） | 推出独立可运行的 `c2t` 本机网关（OpenAI `/v1/chat/completions` + Prefix Diff + Tool-Call Codec） | 验收：用 **Pi / OpenCode / curl** 直接指向 `http://127.0.0.1:<port>/v1`，通过已登录的 Gemini Mac App 跑通一次“读文件 → 改代码 → 跑测试”完整工具循环；同请求重试不重复发送、分叉准确报 `prefix_diverged`。 | 合成桥接 Prefix Diff / Codec 合约测试 + `watcher-wire-smoke.cjs` + 真实 Mac App 空白聊天端到端 |
| **Phase 3：Proof Harness 深度协同升级**（v3.0-beta） | Harness 全面接入 `Chat-to-Token`（含 `X-C2T-*` 桥接感知）+ 持久化磁盘快照 + Deferred Skills | 验收：重启工作台后仍可安全回退上一轮修改；切官方 API Key 与切 Gemini Mac App 共用同一套工作区白名单、会话账本与审批流；上下文压力达阈值时可一键无损 Rollover。 | 重启持久化回退单测 + 双 Provider 切换回归 + Bench of Proof 全套 UI 冒烟（桌面与 390×844） |
| **Phase 4：macOS 原生体验与扩展生态**（v3.0 GA） | macOS 一键整合包（含轻量菜单栏常驻控制）+ Deferred MCP 桥接 + Anthropic `/v1/messages` 兼容面 | 验收：macOS 用户下载安装后无需常驻终端窗口即可随开随用；支持第三方 Anthropic/OpenAI Agent 工具直连 `Chat-to-Token`，也支持在 Bench of Proof 工作台内挂载只读/审批型 MCP 工具。 | 跨平台 CI（macOS/Win/Linux × Py3.9/3.14）+ Mac 启动包真机验收 + MCP 审批审计测试 |

---

## 4. 关键风险与早期验证建议

在正式投入 Phase 2 开发前，建议用最小原型先验证以下 3 个核心假设：

1. **第三方 Agent 的真实提示词膨胀度**：Claude Code / Pi / Cline 等外部 Agent 的 `system prompt` 动辄 8–20 KB，直接发进 Gemini Mac App 首轮是否会触发输入框卡顿或截断？需在 `Chat-to-Token` 设计 `system` 压缩/裁剪策略或分块发送验证。
2. **Prefix Diff 的编辑/分支容错率**：外部 Agent 在压缩历史或重试工具失败时经常改写中间某条消息；需要明确统计主流 Agent（Pi、Cline、OpenCode）实际发出的 `messages[]` 变化模式，把自动 Rollover 做稳。
3. **Anthropic / OpenAI 多工具并行回传对齐**：当单条回复包含 3 个 `tool_calls` 时，标准客户端会紧接着发 3 条独立的 `role: "tool"` 消息；`Chat-to-Token` 必须正确等待全部 3 条 `tool_result` 到齐后再聚合成单条 `{"results":[...]}` 发送给 Gemini，避免每收到 1 条就误发一次。
