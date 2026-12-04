# 批量工具请求

自动连接的 Mac App 和 Gemini 网页都支持批量请求。Gemini 一次提交一组互不依赖的请求，工作台逐项处理，等整批结束后用一条消息回传结果。升级后重新配对即可给原聊天发送新版工具说明。网页端请同时更新扩展。

## 请求格式

发送一个独立的 JSON 数组，可以放在一个 `json` 代码块中。数组包含 2 至 8 项，每项只包含 `tool` 和 `args`。支持 `context`、`list`、`search`、`read`、`tool_help` 和 JSON 形式的 `command`。

```json
[
  {"tool": "read", "args": {"files": ["README.md", {"path": "CHANGELOG.md", "start": 200, "limit": 20}]}},
  {"tool": "command", "args": {"command": "git status --short", "cwd": "."}}
]
```

数组内的 `command` 必填单行命令字符串 `command`，可选 `cwd` 和 `timeout_seconds`。字符串中的引号和反斜杠按 JSON 转义。`LOCALDESK_COMMAND_V1`、`ask_user`、`edit`、`write`、`mkdir` 和 `run` 都单独发送。手动传递时请逐条粘贴，多文件读取可用一条 `read.files` 请求。

### 一条 `read` 读取多个文件

`read.files` 可包含 1 至 8 个文件项。每项用路径字符串或 `{path, ...}` 对象。按行读取可带 `start` 和 `limit`。按字节读取填 `offset_bytes`，可带 `limit_bytes`，续页时附上上一页的 `version`。同一项选择一种范围。每页行数用 `limit`，已有 `max_lines` 请求也可识别，两个字段最多填一个。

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

- 每项到达终态后，工作台再处理下一项。需要审批时会显示单项审批卡和批内位置。拒绝某项会回传该项的取消状态，之后继续处理其他项。
- 数组结构不合法、工具不受支持或 JSON 命令的格式无效时，整组会在执行前退回。请求已进入处理后，某项的文件、参数或执行错误会作为该项结果返回。
- 命令与单条请求遵循相同授权。默认逐条审批。在 **全部允许** 模式下，符合项目白名单或当前 Git 授权的命令可自动运行。[命令权限与限制](reference.md#命令白名单)
- 审批卡五分钟过期。当前项和未处理的后续项会一并过期，已完成的结果仍会回传。断开连接会取消待审批项、停止当前命令并终止后续项。已同步的记录可以在工作台时间线查看。
- 单条三行命令可在第三行用 `&&` 串联步骤。若步骤依赖前一项回执，请等前一轮结果再发下一条。若 Gemini 在一条回复里发多个三行命令块，工作台退回格式错误，等待逐条重发。

## 实现与验证

批量请求复用消息层去重，一条消息对应一个 `Turn`。

```
Turn
 ├─ id / fingerprint          # 消息身份与指纹
 ├─ items: tuple[dict]        # 解析后的 N 个请求
 ├─ results: list             # 逐项终态结果
 ├─ cursor: int               # 下一个待处理项
 └─ reply                     # 全部终态后 = {"results": [...]}
```

- `protocol.py` 判断整条消息是否为批量请求并校验数组和命令格式。网页观察器将独立的工具回复交给工作台判断。
- `server.py` 维护单张待审票据，复用单条命令的授权、锁、中止和回执。释放执行锁后继续处理批内下一项。
- `relay.py` 收集各项结果，负责每项在工作台的显示以及整批的一次回传。诊断导出记录批量级结果和耗时，另记命令异常和预览错误。
- `tests/test_batch.py` 验证上下限、审批顺序、参数错误、过期、断连和结果预算。`tests/test_read_ranges.py` 验证行和字节范围。`tests/watcher-wire-smoke.cjs` 验证网页识别，`tests/smoke_release.py` 验证打包后的工具往返。

最初只支持只读批量，第二期加入 JSON 命令，复用单条命令从审批到回执的机制。原设计记录保留了同文件修改分组和批内乱序执行的讨论。[原设计方案](https://github.com/L3theEden/gemini-local-desk/blob/0b294794250c681801713e207f4c2439b7386093/docs/batch-tool-requests.md)
