# 批量工具请求

自动连接的 Mac App 和 Gemini 网页都支持在一次回复中提交多项操作。工作台按顺序执行，整批完成后一次回传。这个机制节省 Gemini 与工作台之间的消息往返。

## 选择提交方式

| 场景 | 提交方式 | 审批与回执 |
| --- | --- | --- |
| 读取几个已知路径 | 一个 `read` 请求，`files` 含 1 至 8 项 | 一次读取操作，结果见 `result.files` |
| 查询不同资料，或提出多条独立命令 | 一个含 2 至 8 项的 JSON 数组 | 各项按当前权限处理，命令默认逐条审批。整批结果见顶层 `results` |
| 下一步只取决于上一条命令是否成功 | 一个三行命令块，第三行用 `&&` 串联步骤 | 作为一条命令审批，共用工作目录、时限和回执。前一步失败即停止 |
| 下一步需要根据前一步的实际内容决定 | 先发送第一项，收到回执后再决定并发起下一项 | 每项分别回传。例如先搜索，再按命中的路径读取 |

## 请求格式

发送一个独立的 JSON 数组，可以放在一个 `json` 代码块中。数组包含 2 至 8 项，每项只包含 `tool` 和 `args`。支持 `context`、`list`、`search`、`read`、`tool_help` 和 JSON 形式的 `command`。

```json
[
  {"tool": "read", "args": {"files": ["README.md", {"path": "CHANGELOG.md", "start": 200, "limit": 20}]}},
  {"tool": "command", "args": {"command": "git status --short", "cwd": "."}}
]
```

数组内的 `command` 必填单行命令字符串 `command`，可选 `cwd` 和 `timeout_seconds`。字符串中的引号和反斜杠按 JSON 转义。`LOCALDESK_COMMAND_V1`、`ask_user`、`edit`、`write`、`mkdir` 和 `run` 都单独发送。手动传递时请逐条粘贴，多文件读取可用一条 `read.files` 请求。

### 同一条回复提交两条命令

```json
[
  {"tool": "command", "args": {"command": "git status --short"}},
  {"tool": "command", "args": {"command": "git branch --show-current"}}
]
```

默认先显示第 1/2 项的审批卡。第一条执行完成或被拒绝后，才处理第 2/2 项。两项都有结果后，Gemini 会收到同一条回执，其中每条命令有各自的退出码、输出或拒绝状态。

### 一条 `read` 读取多个文件

`read.files` 可包含 1 至 8 个文件项。每项用路径字符串或 `{path, ...}` 对象。按行读取可用 `start` 指定起始行，`limit` 指定行数。按字节读取填 `offset_bytes`，可带 `limit_bytes`，续页时附上上一页的 `version`。同一项选择一种范围。

`read.files` 的文本预算合计 32 KiB，按文件项均分。回执的 `result.files` 与输入顺序一致。文件不存在等错误出现在对应文件项。`files` 结构或参数无效会退回这一条 `read`，工具批量中的其他有效请求仍会处理。[读取参数与续读方法](reference.md#工具能力与限制)

## 返回结果

`results` 位于回执顶层，第几项输入就对应第几项结果。上面的请求回执包含读取结果和命令退出状态。以下省略了部分字段。

```json
{
  "results": [
    {"result": {"tool": "read", "files": [
      {"path": "README.md", "text": "# 样例项目\n", "next_start": null},
      {"path": "CHANGELOG.md", "error": "文件不存在。"}
    ]}},
    {"result": {"tool": "command", "exit_code": 0, "output": ""}}
  ]
}
```

整批回执预算为 32 KiB。工作台先为每项保留执行状态，再按顺序分配输出空间。超出预算的正文会缩减，并用 `batch_truncated` 标记。需要完整文件或列表时可单独请求该项并缩小读取范围。对于已经运行的命令，可先在工作台展开结果核对输出，再决定是否需要执行新命令。

## 审批与中断

- 每项到达终态后，工作台再处理下一项。需要审批时会显示单项审批卡和批内位置。某项失败、被拒绝或运行中被中止时，工作台记录该项结果，继续处理其他独立项。
- 数组结构不合法、工具不受支持或 JSON 命令的格式无效时，整组会在执行前退回。请求已进入处理后，某项的文件、参数或执行错误会作为该项结果返回。
- 命令与单条请求遵循相同授权。默认逐条审批。在 **全部允许** 模式下，符合项目白名单或当前 Git 授权的命令可自动运行。[命令权限与限制](reference.md#命令白名单)
- 审批卡五分钟过期。当前项和未处理的后续项会一并过期，已完成的结果仍会回传。断开连接会取消待审批项、停止当前命令并终止后续项。已同步的记录可以在工作台时间线查看。
- 一条 Gemini 回复只可包含一个三行命令块。如果出现多个，工作台退回格式错误，提示逐条重发。

## 实现与验证

批量请求复用消息层去重，一条 Gemini 回复对应一个 `Turn`。同一消息重投时，工作台根据消息 ID 和内容指纹返回已有进度。完成回传的消息 ID 会被拒绝再次执行。

```
Turn
 ├─ id / fingerprint          # 消息身份与指纹
 ├─ items: tuple[dict]        # 解析后的 N 个请求
 ├─ results: list             # 逐项终态结果
 ├─ cursor: int               # 下一个待处理项
 └─ reply                     # 全部终态后 = {"results": [...]}
```

- `protocol.py` 先校验数组结构和命令格式。Mac 与网页桥接只把已完成的独立工具回复交给工作台处理。
- `server.py` 用 `cursor` 串行处理各项，到达待审项时暂停。批准、拒绝或执行完毕后记录结果，释放执行锁再推进。批内命令复用单条命令的授权、中止与回执机制。
- `relay.py` 按数组原序保存各项结果，更新工作台时间线。全部到达终态后生成一条批量回执，由桥接送回原聊天并确认送达。
- `tests/test_batch.py` 验证上下限、审批顺序、参数错误、过期、断连和结果预算。`tests/test_read_ranges.py` 验证行和字节范围。`tests/watcher-wire-smoke.cjs` 验证网页识别，`tests/smoke_release.py` 验证打包后的工具往返。

最初只支持只读批量，第二期加入 JSON 命令，复用单条命令从审批到回执的机制。原设计记录保留了同文件修改分组和批内乱序执行的讨论。[原设计方案](https://github.com/L3theEden/gemini-local-desk/blob/0b294794250c681801713e207f4c2439b7386093/docs/batch-tool-requests.md)
