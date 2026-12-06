# 前置层产品定义：Chat-to-Token（本机推理网关）

> **定位**：将本机已登录的官方消费端聊天窗口（首选 **macOS Gemini App**，次选 **Chrome/Edge 网页版**）封装为**标准、幂等、可观测的本机回环 LLM 推理网关**，让消费端对话能力以标准 Token / Message / Tool-Call 接口服务于配套的 `Proof Harness` 及任意第三方 Agent。

---

## 1. 产品核心问题与设计哲学

直接把“GUI 聊天框”包装成“标准 LLM API”之所以在业内极易做得不稳定，是因为二者存在四个根本性**阻抗失配（Impedance Mismatch）**：

| 维度 | 标准 LLM API（调用方视角） | 消费端聊天客户端（底层现实） | Chat-to-Token 的解法 |
| :--- | :--- | :--- | :--- |
| **状态模型** | **无状态**：每次请求发送完整 `messages[]` | **有状态**：历史保存在聊天窗口，只能追加新消息 | **前缀差分与状态对齐（Prefix Diffing）** + 越界自动滚切（Rollover） |
| **工具调用** | 原生 `tools[]` JSON Schema 与 `tool_calls` | 无原生函数调用字段，只有纯文本/代码块输入输出 | **Tool-Call Codec**：编译紧凑协议 + 反向解析为标准 `tool_calls` + 2 次自动纠错 |
| **执行并发** | 支持随时发起并发请求 | 单窗口强串行，受草稿、弹窗、切窗、生成锁约束 | **单通道串行队列 + 显式阻塞状态码**（不静默丢弃、不强抢用户输入） |
| **流式与可观测** | 逐 token SSE + 精确 `usage` | Mac AX 无逐字流，网页端存在思考面板/重绘/防抖 | **真实施工态 SSE**（如实区分 `thinking` / `streaming` / `settling` / `waiting_user`，绝不伪造 token 流） |

**核心原则**：`Chat-to-Token` **不执行任何本机文件或 Shell 工具**，不碰项目代码，不存长期聊天正文，只做“可信、幂等、可观测的推理通道转换”。

---

## 2. 对外标准接口面

仅监听 `127.0.0.1:<port>`，强制校验本机 Bearer Token 与 `Host` / `Origin`：

### 2.1 推理协议端点（双兼容）

1. **OpenAI 兼容面（优先，生态覆盖最广）**：
   - `POST /v1/chat/completions`（支持 `stream: true/false`、`tools`、`tool_choice`、`response_format`）
   - `POST /v1/responses`（面向新一代 Agent SDK 的结构化响应与 `previous_response_id` 显式会话延续）
   - `GET /v1/models`（声明当前在线通道映射的逻辑模型，如 `gemini-mac-app`、`gemini-web`）
2. **Anthropic Messages 兼容面（可选第二阶段）**：
   - `POST /v1/messages`（便于 Claude Code / 兼容 Anthropic SDK 的工具直接接入，`tool_use` / `tool_result` 一一映射）

### 2.2 通道管理与可观测端点（控制面）

- `GET /c2t/v1/channels`：列出当前可用通道（`mac-ax` / `browser-ext` / `native-api`）、绑定状态、估算上下文水位与健康度。
- `POST /c2t/v1/channels/{id}/bind` / `pair` / `resume` / `unbind`：建立、配对、接回或断开底层聊天绑定。
- `GET /c2t/v1/events`（SSE）：实时推送通道事件（`channel_ready`、`draft_blocked`、`modal_waiting`、`window_grace`、`rollover_suggested`、`rate_limited`、`disconnected`）。
- `POST /c2t/v1/sessions/{id}/rollover`：显式触发会话滚切（在新的空白聊天中用压缩摘要重建上下文）。

---

## 3. 核心机制设计

### 3.1 Session Prefix Diff（无状态 API ↔ 有状态聊天窗对齐）

这是 `Chat-to-Token` 最关键的引擎模块：

1. **会话锚定**：调用方通过请求头 `X-C2T-Session: <session_id>`（或基于首条消息 + `system` 哈希自动推导）关联到一个本机逻辑会话。网关在内存中维护该会话已成功送达底层聊天的有序消息指纹链 `[H(m0), H(m1), ..., H(mk)]`。
2. **正常增量追加（Happy Path）**：
   - 当调用方发来 `[m0, ..., mk, m(k+1)]`（例如一条新的 `user` 追问，或一组紧跟上轮 `tool_calls` 的 `tool` 结果）：
   - 网关校验前 `k+1` 条指纹与已送达链完全一致，**只将增量 `m(k+1)` 序列化并发送到聊天窗口**，绝不重发历史，保持原聊天干净与低延迟。
3. **同请求重试幂等（Idempotency）**：
   - 若调用方超时重试发送完全相同的 `[m0..m(k+1)]`（配合 `Idempotency-Key` 或哈希匹配），网关直接返回已接收/正在等待的同一轮结果，**绝不二次点击发送**。
4. **前缀分叉与滚切（Divergence & Rollover）**：
   - 若调用方修改了早期历史、执行了上层上下文压缩，或 `system`/`tools` 发生不兼容变更：
   - **默认安全策略（Explicit）**：返回结构化错误 `409 prefix_diverged`（附带建议动作 `rollover_required`），交由 `Proof Harness` 或用户确认开新空白聊天；
   - **托管自动滚切模式（Auto-Rollover，可选）**：由网关自动在新空白聊天重建 `system + tools + 压缩历史` 并绑定新窗口，向上返回 `X-C2T-Rollover: true`。

### 3.2 Tool-Call Codec（工具声明编译与反向解析）

负责把标准 API 的 `tools[]` 透明编译为消费端聊天可稳定遵循的文本协议：

1. **入站编译（API `tools[]` → 聊天首轮协议）**：
   - 继承 Local Desk v2.x 验证过的单轨 JSON 协议经验：
     - 将高频工具（≤ 8 个）压成极简规范签名（`name {req,opt?}`）随首轮发出；
     - 超出配额的低频工具自动折叠为按需目录，网关内置虚拟工具 `c2t_tool_help`（对上层调用方透明拦截并本地回答，不打断上层循环！），保护首轮上下文预算；
     - 保留防间接提示词注入的数据边界声明（所有 `tool_result` 均以纯数据信封回传）。
2. **出站解析（聊天回复 → 标准 `tool_calls[]`）**：
   - 复用经过 59 组线格式用例检验的严格独立请求分类器（禁止执行正文中夹带的示例、表格、引用或文件回显）；
   - 单对象 `{"tool":...,"args":...}` → 转换为 1 个标准 `tool_calls` 项（分配稳定 `call_id`）；
   - 2–8 项批量数组 `[{...}, ...]` → 转换为 N 个并行 `tool_calls` 项，上层依次回传对应的 `tool` 消息后，网关聚合为单条 `{"results":[...]}` 一次发回聊天，**让标准单次 API 生态也免费获得批量往返优化**！
3. **透明自愈（Auto-Repair）**：
   - 若模型输出了可识别但语法有误的工具 JSON（如漏转义引号、多余尾逗号），网关在底层聊天自动回传具体行列诊断并请求修正（单轮最多 2 次；命令转义连续第 2 次失败自动提示免转义三行兜底）；
   - 若自愈成功，上层调用方直接收到干净合法的 `tool_calls`，完全无感；若 2 次后仍失败，返回带 `raw_text` 与 `x_c2t_parse_warning` 的普通文本回复，供上层 Harness 呈现「按工具请求预览」软恢复入口。

### 3.3 传输驱动插件层（Transport Drivers）

所有驱动实现统一接口：`health()`, `bind()`, `send(text)`, `poll()`, `stop()`：

| 驱动 | 优先级 | 实现要点 | 关键鲁棒性保障 |
| :--- | :--- | :--- | :--- |
| **`mac-ax`** | **P0（主力）** | 继承 `mac_ax.py` / `mac_chat.py`，通过 macOS 辅助功能直连官方 Gemini Mac App | 零剪贴板劫持、不强抢焦点、双次确认回执、原始 Markdown 表格优先、兼容批量回执与赞/踩已选中态、闲置短暂切窗 2 次宽限重试、持久化聊天指纹加速重连 |
| **`browser-ext`** | **P1（次选）** | 继承 `extension/` MV3 扩展，连接 Chrome/Edge 网页版 | 支持 `/app` 与 `/gem`、思考/代码块活跃进度防 150s 误超时、非文本卡片优雅收敛、后台标签心跳保活、支持网页刷新后的配对恢复 |
| **`native-api`** | **P2（直通）** | 透传官方 Gemini / OpenAI / Anthropic API | 供用户有 API Key 时无切换成本直连，也可作为高并发子任务（如摘要压缩、代码搜索重排）的辅助路由 |

### 3.4 上下文水位与健康度估算

由于消费端聊天不返回真实 `prompt_tokens`：
- 网关维护每个会话的**字符/估算 Token 累计计数**（按中英文分权估算）、**往返轮数**与**近期格式错误次数**；
- 在每个响应的 `usage` 字段返回明确标注估算值的计数，并通过扩展头 `X-C2T-Context-Pressure: low | medium | high` 提醒上层 Harness 适时触发压缩续接（例如累计估算 > 60k tokens 或轮次 ≥ 18 轮或连续出现协议漂移）。

### 3.5 单轮调度与通道状态机

为彻底消除 GUI 桥接下的重复发送与半截回复问题，每个通道严格运行在显式状态机之上：

```text
  IDLE
   │ 收到请求 + Prefix Diff 校验通过
   ▼
  PREFLIGHT ──(草稿阻塞/弹窗/窗口不可用)──▶ BLOCKED (409/503，不写入输入框)
   │ 核对原聊天绑定与输入框为空
   ▼
  DISPATCHING ──(写入文本 + 触发发送)──▶ WAITING_RECEIPT
                                             │
                 ┌───(超时未核对到新消息落屏)───┴───(核对到新消息落屏)───┐
                 ▼                                                      ▼
            UNCERTAIN (504)                                        GENERATING
      [锁定通道，严禁自动重发，                                        │ 监测生成/思考/代码块进展
       等待人工核对原聊天或显式 resume]                                  ▼
                                                                    SETTLING
                                                                       │ 操作栏稳定 + 双次读一致
                                                                       ▼
                                                                 CODEC_PARSE
                                                      ┌───(可自愈格式错，≤2次)───┘
                                                      ▼
                                                  COMPLETED ──▶ IDLE
```

**核心不变式**：
- 进入 `WAITING_RECEIPT` 后若在确认窗口内未读回刚发出的消息，必须转入 `UNCERTAIN` 并锁定自动发送，直到用户或上层通过 `resume` 核对原聊天真实进度。
- `SETTLING` 阶段在 Mac App 必须等待回复操作栏稳定（且区分表内复制按钮与回复复制按钮），在网页端兼容长思考与长代码块持续增长的活跃态，避免误截断。

---

## 4. 标准协议报文与 SSE 线格式示例

### 4.1 批量工具请求映射到标准 `tool_calls`

当上层发起 `POST /v1/chat/completions`（带 `tools[]`），Gemini 在底层聊天返回 2 项只读数组 `[{"tool":"read",...},{"tool":"search",...}]` 时，网关自动输出标准多工具响应：

```json
{
  "id": "chatcmpl_c2t_01J9X...",
  "object": "chat.completion",
  "created": 1796544000,
  "model": "gemini-mac-app",
  "choices": [
    {
      "index": 0,
      "message": {
        "role": "assistant",
        "content": null,
        "tool_calls": [
          {
            "id": "call_c2t_1",
            "type": "function",
            "function": {
              "name": "read",
              "arguments": "{\"path\":\"localdesk/server.py\",\"start\":1,\"limit\":120}"
            }
          },
          {
            "id": "call_c2t_2",
            "type": "function",
            "function": {
              "name": "search",
              "arguments": "{\"query\":\"work_lock\"}"
            }
          }
        ]
      },
      "finish_reason": "tool_calls"
    }
  ],
  "usage": {
    "prompt_tokens": 1840,
    "completion_tokens": 96,
    "total_tokens": 1936,
    "x_c2t_estimated": true
  }
}
```

上层依次执行两个工具并携带两条 `role: "tool"`（`tool_call_id` 分别为 `call_c2t_1`、`call_c2t_2`）再次请求时，网关一次性聚合成 `{"results":[...]}` 发送到绑定聊天，避免拆成两次 GUI 往返。

### 4.2 流式响应（`stream: true`）的真实阶段推送

在确认模型输出不是工具 JSON 之前，不向 `delta.content` 吐出原始字符（防止把半截 `{ "tool": ...` 漏给客户端渲染器），而是通过标准 SSE 注释或控制面事件如实汇报阶段：

```text
: c2t-phase {"phase":"preflight","channel":"mac-ax"}

: c2t-phase {"phase":"generating","elapsed_ms":3400}

data: {"id":"chatcmpl_c2t_01J9X...","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"role":"assistant","content":"已完成核对，测试全部通过。"},"finish_reason":null}]}

data: {"id":"chatcmpl_c2t_01J9X...","object":"chat.completion.chunk","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}

data: [DONE]
```

### 4.3 结构化错误响应体

```json
{
  "error": {
    "type": "c2t_channel_error",
    "code": "draft_blocked",
    "message": "绑定的 Gemini 聊天输入框存在未发送草稿，已暂停发送以避免覆盖用户输入。",
    "channel": "mac-ax",
    "retryable": false,
    "suggested_action": "clear_draft_and_retry"
  }
}
```

---

## 5. 第三方 Agent 生态适配策略

为了避免“理论上兼容 OpenAI API，实战中接一个崩一个”，`Chat-to-Token` 针对主流第三方 Agent 的常见行为模式内置专门适配策略：

| 第三方客户端特征 | 潜在阻抗问题 | Chat-to-Token 适配策略 |
| :--- | :--- | :--- |
| **超大 `system prompt`**（如 Cline / Claude Code 动辄 10–25 KB） | 首轮直接贴进 GUI 输入框易卡顿，且挤占消费端上下文 | 首轮按配置保留核心指令，可选开启 `system_budget` 警告或紧凑折叠重复工具说明 |
| **海量 `tools[]`（20–60 个工具）** | 全量展开 JSON Schema 导致首轮协议过长、模型忘记格式 | 自动按使用频率/声明顺序保留前 8 个紧凑签名，其余折入网关内置虚拟工具 `c2t_tool_help` |
| **多 `tool_calls` 顺序回传** | 上层可能一次发完所有 `tool` 结果，也可能分批提交 | 严格比对上一轮待回传 `call_id` 集合，到齐后聚合成单条 `{"results":[...]}` 发送 |
| **客户端自带上下文压缩** | 压缩后会改写早期 `messages[]`，破坏前缀连续性 | 检测到历史前缀被摘要替换时，在 `explicit` 模式报 `409 prefix_diverged`，在 `auto_rollover` 模式自动开新空白聊天重建上下文 |
| **盲目指数退避重试** | 遇到 `504 delivery_uncertain` 若客户端自动重试，会造成聊天重复发消息 | 明确返回 `retryable: false` + 锁定同 `Idempotency-Key` / 相同消息哈希，拦截无脑重发 |

---

## 6. CLI 与本机配置面

独立运行时提供克制、可脚本化的命令行入口（默认复用同一 Python 3.9+ 标准库实现）：

- `c2t serve [--host 127.0.0.1] [--port 18432] [--driver mac-ax|browser-ext]`：启动本机推理网关。
- `c2t channels`：查看当前已探测通道、绑定聊天指纹、状态机阶段与上下文压力。
- `c2t bind --driver mac-ax [--pair]`：交互式绑定新空白聊天或按配对码接回已有聊天。
- `c2t token create [--label pi] [--ttl 24h]` / `c2t token revoke <id>`：签发与吊销本机访问令牌。

配置与令牌元数据以 `0700` / `0600` 权限存放在 `~/.c2t/`（仅存通道绑定指纹、令牌哈希与运行配置，**默认不落盘对话正文**）。

---

## 7. 错误语义与可观测性

所有底层 GUI 异常必须映射为**稳定、可编程处理的标准错误码**，避免上层 Agent 陷入盲目重试：

| HTTP 状态 | 错误码 | 含义 | 上层建议行为 |
| :--- | :--- | :--- | :--- |
| `409` | `draft_blocked` | 原聊天输入框有用户未发送草稿 | 挂起并提示用户清空原窗口草稿后继续 |
| `409` | `prefix_diverged` | 请求历史与绑定聊天前缀分叉 | 触发新聊天 Rollover 或用户确认 |
| `423` | `channel_busy` | 底层通道正有上一轮在生成或发送 | 排队等待或返回忙态 |
| `429` | `upstream_rate_limited` | 识别到官方客户端限流/配额提示 | 停止自动重试并展示冷却提示 |
| `503` | `modal_waiting` / `window_unavailable` | 原页面弹窗阻挡或 Mac 窗口不可用 | 通过 SSE 通知 UI 引导用户处理原窗口 |
| `504` | `delivery_uncertain` | 点击发送后未核对到回执 | **严禁自动重发**，等待人工核对原聊天 |

---

## 8. 安全边界与合规红线

1. **严格单机回环**：默认仅监听 `127.0.0.1`，不提供公网监听或跨机代理开关。
2. **单用户效率工具定位**：明确服务于用户本机已合法登录的个人或企业账号，**不做多账号号池、不绕过验证码/风控、不支持商业转售 API**。
3. **隐私零落盘**：网关默认不在磁盘保存完整对话正文，诊断导出延续固定事件枚举脱敏机制（零原文、零路径、零凭据）。
4. **认证收敛**：面向本机其他工具提供可手动生成的短期/作用域受限 Local Token，支持一键吊销。
