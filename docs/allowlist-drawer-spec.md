# 命令白名单右侧抽屉优化设计方案

> 面向后续前端开发，配套离线可交互原型见 [allowlist-drawer-preview.html](./allowlist-drawer-preview.html)。

## 1. 现状问题诊断

对照 `localdesk/static/index.html`、`localdesk/static/style.css` 与 `localdesk/static/app.js` 的当前实现，右侧「命令白名单」抽屉（`#trusted-dialog`）存在以下明确显示与交互缺陷：

### 1.1 严重样式错配（项目推荐命令区域）

- **CSS 与 DOM 脱节**：`style.css` 第 194 行保留了旧版折叠手风琴样式：
  ```css
  .allowlist-preset > button { display:flex; align-items:center; justify-content:space-between; width:100%; padding:6px 0; text-align:left }
  .allowlist-preset > button::after { content:""; width:6px; height:6px; border:solid currentColor; border-width:0 1px 1px 0; transform:rotate(45deg) }
  ```
  而 `app.js` 第 607–618 行实际渲染的是 `<strong>` + `<code>` + `<button class="secondary">信任</button>`。
- **导致的视觉故障**：
  1. 「信任」按钮被 `.allowlist-preset > button` 覆盖，**被强行拉成 `width: 100%` 整行宽**，丢失 `.secondary` 的居中与左右留白。
  2. 「信任」按钮右侧凭空多出一个**向下折叠箭头（`::after`）**，误导用户以为是展开面板。
  3. `<strong>` 与 `<code>` 为行内元素直接拼接，无间距无换行（如 `Pytest 测试pytest -q` 粘连在一起）。
  4. 当推荐命令没有 `alias` 时，`title.textContent = alias || command` 与 `code.textContent = command` 会把同一条命令**重复显示两遍**。
  5. `style.css` 第 195 行的 `.allowlist-preset-preview`、`.allowlist-preset-programs` 已无对应 DOM，属于死代码。

### 1.2 信息层级与分区混乱

- **推荐命令喧宾夺主**：`#allowlist-presets` 位于 `#allowlist-list` 之上。当项目发现 6–16 条推荐命令时，**用户真正关心的「已信任命令」会被整屏顶出可视区**。
- **缺少区块标题与边界**：已信任列表、Git 策略、手动添加表单三者没有 `<h3>` 标题与明确分隔线，视觉上混作一团。
- **未交代当前生效条件**：白名单和 Git 策略仅在「全自动」模式生效。当前处于 `询问 / 只读 / 读写` 模式时，抽屉里只有顶部一句灰色长段落；下方 `#git-policy` 下拉框静默置灰，用户难以一眼理解为何不可选。

### 1.3 列表条目、告警与表单体验问题

- **元信息排版拥挤**：`工作目录 . · 程序 /opt/homebrew/bin/python3` 拼在单行 `<span>` 内，在 460px 抽屉中长路径折行零乱；`source`（手动添加 / 项目发现 / 启动任务）缺少轻量语义区分。
- **上限不可见**：后端限制最多 64 条规则（`MAX_ALLOWLIST_ENTRIES = 64`），界面未展示当前计数（`N / 64`）。
- **异常告警权重不足**：`#allowlist-warning`（本机配置文件受损）仅使用普通 `.side-hint` 灰字，容易被忽略。
- **报错位置远离操作点**：`#allowlist-status` 位于列表上方，用户在抽屉底部点「信任这条命令」触发校验错误时，提示可能落在滚动视口之外。
- **表单细节遗漏**：`app.js` 第 625 行添加成功后清空了 `#allowlist-entry` 与 `#allowlist-cwd`，但**漏清了 `#allowlist-alias`**；表单未提示字面命令限制（不支持管道、重定向、`&&`、引号），用户容易输入失败。

---

## 2. 设计原则与边界

严格延续 [ui-redesign-spec.md](./ui-redesign-spec.md) 的「验真工作台（The Bench of Proof）」语言与安全红线：

1. **统一视觉令牌**：复用 `style.css` 现有明暗双主题变量（`--bg-canvas`、`--bg-surface`、`--bg-elevated`、`--border-hairline`、`--text-primary`、`--text-muted`、`--accent-vermilion`、`--status-pass`、`--status-pending`、`--status-fail`）。
2. **克制与去噪**：零眉标、零装饰性彩色胶囊、零卡片套卡片；用 `1px` 细线、区块标题与留白划分层级。字号严格限定 `18px`（抽屉标题）、`14px`（正文/命令/按钮）、`13px`（辅助信息/路径/计数）。
3. **不越权、不改协议**：不改变 `allowlist.py`、`server.py` 的校验与存储逻辑；项目发现命令仍仅作建议，不自动授权；Git 权限仍为会话级、重启归零。
4. **渐进披露**：首屏优先呈现「生效状态 + 已信任命令」，推荐命令与手动添加结构紧凑，避免 460px 抽屉变成超长表单。

---

## 3. 重构后的信息架构（4 段式布局）

抽屉宽度保持 `var(--drawer-size)`（桌面 `460px`，`<= 820px` 全屏覆盖），内部按使用频率与风险清晰分为 4 个纵向区块：

### 区块 0：生效状态条 + 异常告警槽（紧接抽屉标题下方）

- **模式生效提示条（`.allowlist-mode-bar`）**：单行轻量状态条（`1px` 细线 + 左侧 `2px` 语义边线），根据当前全局 `mode` 动态显示：
  - `mode === "all"`（全自动）：绿色左线（`--status-pass`），文案：`全自动模式已启用：下方规则匹配时自动执行（单次最长 30 秒）。`
  - `mode !== "all"`（询问 / 只读 / 读写）：中性/琥珀左线（`--status-pending`），文案：`当前为「{模式名}」模式，规则暂不自动放行；切至「全自动」后生效。`
- **配置文件受损警告（`#allowlist-warning`）**：仅当 `data.allowlist_warning` 非空时显示，升级为高辨识度告警条（`--status-fail-bg` 底色 + `--status-fail` 左线与文字），不再使用普通灰字。

### 区块 1：已信任命令（主区块，首屏可见）

- **区头（`.allowlist-section-head`）**：左侧 `<h3>已信任命令</h3>`，右侧等宽表格数字计数 `<span class="allowlist-count">3 / 64</span>`。
- **规则行（`.allowlist-row`）**：双栏 flex 布局（左列 `flex: 1; min-width: 0`，右列操作按钮 `flex: none; align-self: flex-start`），行间以 `1px solid var(--soft-line)` 分隔：
  - **第一行（标题行，可选）**：若存在 `alias` 或 `source === "legacy_task"`，显示加粗 `alias`（`14px`）与极轻文字后缀（如 `· 启动任务` 或 `· 项目推荐`，纯 `--text-muted` 文本，不加胶囊边框）。
  - **第二行（命令原文）**：`<code class="allowlist-cmd">` 独立成块，等宽 `13px`，`--bg-canvas` 微底色或清晰缩进、`overflow-wrap: anywhere`，逐字完整展示不截断。
  - **第三行（绑定元数据）**：紧凑两段信息 `工作目录 . · 程序 /usr/bin/git`（保持与现有文本模式兼容），使用 `13px` `--text-muted`，`overflow-wrap: anywhere`；鼠标悬停完整 `title` 可核对。
  - **右侧操作**：普通条目为 `.quiet`「移除」按钮（hover 时文字转为 `--status-fail` 提示移除语义）；`legacy_task` 条目保持禁用的「启动任务」按钮并附 `title` 说明。
- **空状态**：无条目时显示带虚线/细线边框的紧凑空态块，保留精确文案 `尚未添加受信任命令`，辅以一句 `可从下方项目推荐中一键信任，或手动登记精确命令。`

### 区块 2：本次会话 Git 自动执行（独立分隔区块）

- 上方以 `1px solid var(--soft-line)` 与 `20px` 间距分隔。
- 区头：`<h3>本次工作台的 Git 自动执行权限</h3>` + 右侧轻量状态文字（`重启后重置`）。
- 保留原生 `<select id="git-policy">` 三个档位（`off` / `read` / `write`），下方动态展示**当前所选档位的具体说明**：
  - `off`：所有 Git 命令均逐条弹窗审批。
  - `read`：仅自动放行只读检查（如 `status`、`diff`、`log`），写入仍需审批。
  - `write`：左侧亮 `--status-pending` 提示线，明确提醒「允许修改仓库状态、提交与推送远端，请审慎使用」。
- **非全自动模式说明**：当 `mode !== "all"` 且 `gitPolicy === "off"` 时，保留控件 `disabled`，紧邻下方显示一行提示：`需先在底部输入区切至「全自动」模式后才能开启。`

### 区块 3：添加受信任命令（整合推荐与手动登记）

采用「项目推荐优先 + 手动添加收底」的紧凑组织：

#### 3.1 项目推荐命令（`#allowlist-presets`）

- 仅在存在未添加的发现命令时显示（与当前一致：`hidden = !box.childElementCount`）。
- 使用 `<details id="allowlist-presets-disclosure" open>`（当推荐数 `> 4` 时默认只展示前 4 条或支持一键收起，避免撑长抽屉；默认展开保证自动化测试与首次发现可见）。
- **彻底修复 `.allowlist-preset` 布局**：
  - 改为与 `.allowlist-row` 对齐的**左右双栏行布局**（`display: flex; align-items: flex-start; gap: 12px`）：
    - 左侧 `.allowlist-preset-info`（`flex: 1; min-width: 0; display: grid; gap: 3px`）：
      - 若 `alias` 存在且 `alias !== command`，显示 `<strong>{alias}</strong>`；**不再在无别名时重复输出命令**。
      - 下方独立一行显示 `<code>{command}</code>`（等宽 `13px`，`overflow-wrap: anywhere`）。
      - 若 `cwd && cwd !== "."`，补一行 `13px` 灰字 `工作目录 {cwd}`。
    - 右侧 `<button type="button" class="secondary" data-add-preset>信任</button>`（`flex: none; width: auto; white-space: nowrap`），**彻底移除 `width: 100%` 和 `::after` 箭头**。

#### 3.2 手动登记命令（`.allowlist-add`）

- 区头：`<h3>手动添加命令</h3>`。
- 表单布局：清晰的两组行距，去除 `grid gap` 与 `dialog label margin` 冲突：
  1. **完整命令**（必填，置顶，最高频输入）：`<input id="allowlist-entry">` 等宽字体（`font-family: var(--font-mono)`），占位符 `例如 git status --short`，下方附一行 `13px` 语法说明：`仅支持独立程序与字面参数，不支持引号、管道或 &&。`
  2. **双栏可选行（`.allowlist-add-meta`）**：桌面端 2 列（`grid-template-columns: 1fr 1fr; gap: 10px`），窄屏 `<= 520px` 自动回退单列：
     - `工作目录（项目相对路径）`（`#allowlist-cwd`，等宽字体，默认 `.`）
     - `显示名称（可选）`（`#allowlist-alias`，最多 40 字）
  3. **提交行（`.allowlist-add-footer`）**：左侧主次按钮 `<button id="allowlist-add" class="secondary">信任这条命令</button>`，右侧或紧接下方展示 `#allowlist-status`（就近反馈校验/接口错误，使用 `--status-fail` 语义色）。

---

## 4. 关键 CSS 改动规范

开发时直接替换 `localdesk/static/style.css` 第 194–196 行的旧白名单样式，并移除第 41 行 `.allowlist-preset>button::after` 的过渡声明：

```css
/* 命令白名单抽屉 */
.allowlist-mode-bar {
  padding: 9px 12px;
  margin-bottom: 14px;
  border: 1px solid var(--soft-line);
  border-left: 2px solid var(--status-pending);
  border-radius: 4px;
  background: var(--canvas);
  color: var(--secondary);
  font-size: var(--text-sm);
  line-height: 1.5;
}
.allowlist-mode-bar[data-active="true"] {
  border-left-color: var(--status-pass);
}
#allowlist-warning {
  padding: 9px 12px;
  margin: 0 0 14px;
  border: 1px solid var(--soft-line);
  border-left: 2px solid var(--status-fail);
  border-radius: 4px;
  background: var(--status-fail-bg);
  color: var(--status-fail);
  font-size: var(--text-sm);
  line-height: 1.5;
}
.allowlist-section {
  padding-top: 16px;
  margin-top: 16px;
  border-top: 1px solid var(--soft-line);
}
.allowlist-section:first-of-type {
  padding-top: 0;
  margin-top: 0;
  border-top: 0;
}
.allowlist-section-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}
.allowlist-section-head h3 {
  margin: 0;
  font-size: var(--text-body);
  font-weight: 600;
}
.allowlist-count {
  font-family: var(--font-mono);
  font-size: var(--text-sm);
  color: var(--muted);
}

/* 已信任命令列表 */
#allowlist-list { margin: 0; }
.allowlist-empty {
  padding: 14px 12px;
  border: 1px dashed var(--line);
  border-radius: 4px;
  color: var(--muted);
  font-size: var(--text-sm);
  line-height: 1.55;
}
.allowlist-empty strong { display: block; color: var(--secondary); font-weight: 500; margin-bottom: 2px; }
.allowlist-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 0;
  border-top: 1px solid var(--soft-line);
}
.allowlist-row:first-child { border-top: 0; padding-top: 4px; }
.allowlist-rule { flex: 1; min-width: 0; display: grid; gap: 4px; }
.allowlist-rule-head { display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap; }
.allowlist-rule strong { font-size: var(--text-body); font-weight: 600; color: var(--ink); }
.allowlist-source { font-size: var(--text-sm); color: var(--muted); }
.allowlist-rule code {
  display: block;
  padding: 5px 8px;
  border-radius: 4px;
  background: var(--canvas);
  border: 1px solid var(--soft-line);
  color: var(--ink);
  overflow-wrap: anywhere;
  line-height: 1.45;
}
.allowlist-meta { display: block; font-size: var(--text-sm); color: var(--muted); overflow-wrap: anywhere; }
.allowlist-row .quiet { flex: none; margin-top: 2px; }
.allowlist-row .quiet:hover:not(:disabled) { color: var(--status-fail); }

/* 项目推荐命令（修复旧手风琴样式冲突） */
.allowlist-presets { margin: 0; }
.allowlist-preset {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 0;
  border-top: 1px solid var(--soft-line);
}
.allowlist-preset:first-child { border-top: 0; padding-top: 4px; }
.allowlist-preset-info { flex: 1; min-width: 0; display: grid; gap: 3px; }
.allowlist-preset-info strong { font-size: var(--text-body); font-weight: 500; color: var(--ink); }
.allowlist-preset-info code {
  display: block;
  font-size: var(--text-sm);
  color: var(--secondary);
  overflow-wrap: anywhere;
}
.allowlist-preset .secondary { flex: none; width: auto; white-space: nowrap; padding: 5px 11px; font-size: var(--text-sm); }

/* 手动添加表单 */
.allowlist-add { display: grid; gap: 10px; margin-top: 0; }
.allowlist-add label { margin: 0 0 4px; }
.allowlist-add-field { display: grid; gap: 0; min-width: 0; }
.allowlist-add-meta { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
#allowlist-entry, #allowlist-cwd { font-family: var(--font-mono); font-size: var(--text-sm); }
.allowlist-add-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
#allowlist-status:not(:empty) { color: var(--status-fail); font-size: var(--text-sm); margin: 0; }

@media (max-width: 520px) {
  .allowlist-add-meta { grid-template-columns: 1fr; }
}
```

---

## 5. 开发落地清单与测试兼容性

### 5.1 需要修改的文件

1. **`localdesk/static/index.html`**（`#trusted-dialog` 内）：
   - 按 4 段式结构重组 `#allowlist-settings`：生效状态条（`#allowlist-mode-bar`）+ `#allowlist-warning` → 已信任命令区块（`#allowlist-list` + `#allowlist-count`）→ Git 自动执行区块（`#git-policy` + `#git-policy-help`）→ 项目推荐命令（`#allowlist-presets`）→ 手动添加表单（`.allowlist-add`，`#allowlist-status` 移至提交按钮附近）。
2. **`localdesk/static/style.css`**：
   - 移除第 41 行 `.allowlist-preset>button::after`。
   - 移除第 194–196 行旧 `.allowlist-preset`、`.allowlist-preset-preview`、`.allowlist-preset-programs` 与旧 `#allowlist-list` 规则，替换为第 4 节的新规则。
3. **`localdesk/static/app.js`**：
   - `controls()` 中同步更新 `#allowlist-mode-bar` 的文案与 `data-active` 属性，以及非 `all` 模式下 `#git-policy-help` 的解锁提示。
   - `renderAllowlist()`：更新 `#allowlist-count`（`${allowlist.length} / 64`）；空态渲染结构化 `.allowlist-empty`（仍包含精确文本 `尚未添加受信任命令`）；非空条目按 `.allowlist-rule-head` + `<code>` + `.allowlist-meta` 渲染。
   - `renderAllowlistPresets(commands)`：用 `.allowlist-preset-info` 包裹左侧内容；仅在 `alias && alias !== command` 时渲染 `<strong>`；移除重复命令展示。
   - `mutateAllowlist("add", ...)` 成功后补充清空 `$("allowlist-alias").value = ""`；并同步重新过滤已展示的推荐命令列表，避免已信任的推荐项在 `refresh()` 返回前短暂残留。

### 5.2 必须保留的 DOM / 测试契约

以下选择器与文案被现有自动化测试依赖（`tests/chat-ui-smoke.cjs`、`tests/v2-ui-smoke.cjs`、`tests/proof-ui-smoke.cjs`、`tests/motion-ui-smoke.cjs`），重构时**务必原样保留**：

| 依赖项 | 用途与断言位置 |
| --- | --- |
| `#trusted-dialog`、`#allowlist-settings`、`#allowlist-list` | 面板开关与列表容器（`chat-ui-smoke.cjs:514`、`motion-ui-smoke.cjs:137`） |
| 文案 `尚未添加受信任命令` | 空列表断言（`chat-ui-smoke.cjs:520,530,568`） |
| `.allowlist-preset` 内按钮文字 `信任` | 项目推荐一键信任（`chat-ui-smoke.cjs:521-524`） |
| `aria-label="移除白名单命令 ${command}，工作目录 ${cwd}"` | 移除按钮精确匹配（`chat-ui-smoke.cjs:529,567`） |
| 元数据文案 `工作目录 ${cwd} · 程序 ${program}` | 正则 `/工作目录 资料 · 程序.*git/i`（`chat-ui-smoke.cjs:536`） |
| 表单 `<label>`：`完整命令`、`工作目录（项目相对路径）` | `getByLabel` 定位输入框（`chat-ui-smoke.cjs:532-533`） |
| 按钮文字 `信任这条命令` | 手动添加提交（`chat-ui-smoke.cjs:534`） |
| `#git-policy` 及其 `off` / `read` / `write` 值 | Git 策略断言（`v2-ui-smoke.cjs:82`、`chat-ui-smoke.cjs:510`） |

### 5.3 实施后验证命令

```sh
python3 scripts/build.py
node tests/chat-ui-smoke.cjs
node tests/v2-ui-smoke.cjs
node tests/proof-ui-smoke.cjs
node tests/motion-ui-smoke.cjs
```
