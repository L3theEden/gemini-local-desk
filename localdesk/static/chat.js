"use strict";

const ChatView = (() => {
  const paths = {
    panel:"M3 5h18v14H3z M9 5v14", close:"m6 6 12 12 M18 6 6 18",
    folder:"M3 7c0-1.1.9-2 2-2h5l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
    chevron:"m6 9 6 6 6-6", chat:"M20 14a3 3 0 0 1-3 3H9l-5 4V6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2z",
    external:"M14 4h6v6 M20 4 10 14 M10 5H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-5",
    monitor:"M3 4h18v13H3z M12 17v4 M8 21h8",
    globe:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z M3 12h18 M12 3c5 5 5 13 0 18-5-5-5-13 0-18z",
    book:"M3 5q4-2 9 1 5-3 9-1v14q-4-2-9 1-5-3-9-1z M12 6v14",
    search:"M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0z M15 15l6 6",
    list:"M9 6h12 M9 12h12 M9 18h12 M3 6h1 M3 12h1 M3 18h1",
    terminal:"M3 4h18v16H3z M6 9l3 3-3 3 M12 15h4",
    clipboard:"M8 4H6a2 2 0 0 0-2 2v14h16V6a2 2 0 0 0-2-2h-2 M9 2h6v5H9z",
    "arrow-up":"M12 20V4 M5 11l7-7 7 7", shield:"M12 3 4 6v6q0 5 8 9 8-4 8-9V6z M8 12l3 3 5-6",
    check:"m5 12 4 4L19 6", clock:"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z M12 7v5l3 2",
    file:"M5 3h8l6 6v12H5z M13 3v6h6 M8 13h8 M8 17h6",
    edit:"m4 16 11-11 4 4L8 20H4z M13 7l4 4", warning:"M12 3 2 21h20z M12 9v5 M12 17v.5"
  };
  function icon(name) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    const path = document.createElementNS(ns, "path");
    for (const [key,value] of Object.entries({viewBox:"0 0 24 24",width:"19",height:"19",fill:"none",stroke:"currentColor","stroke-width":"1.65","stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":"true"})) svg.setAttribute(key,value);
    path.setAttribute("d",paths[name] || paths.file);
    svg.append(path);
    return svg;
  }
  function node(tag, cls, content) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (content != null) el.textContent = content;
    return el;
  }
  function reviewText(value) {
    return String(value ?? "").replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]/gu,
      char => "⟨U+" + char.codePointAt(0).toString(16).padStart(4,"0").toUpperCase() + "⟩");
  }
  function detail(output, tool, value, hunks) {
    if (Array.isArray(hunks) && hunks.length) {
      output.replaceChildren(); output.hidden = false;
      for (const hunk of hunks) {
        output.append(node("span","diff-hunk",`@@ -${hunk.old_start} +${hunk.new_start} @@`));
        const grid = node("span","diff-grid");
        const lines = hunk.lines || [];
        for (let i = 0; i < lines.length; i++) {
          const line = lines[i], row = node("span","diff-row " + (line.kind === "add" ? "addition" : line.kind === "remove" ? "deletion" : ""));
          row.append(node("span","diff-num",line.old_lineno ?? ""),node("span","diff-num",line.new_lineno ?? ""));
          const code = node("span","diff-code"), text = reviewText(line.text);
          const other = line.kind === "remove" && lines[i+1]?.kind === "add" ? lines[i+1] : line.kind === "add" && lines[i-1]?.kind === "remove" ? lines[i-1] : null;
          if (other) {
            const chars = [...text], sibling = [...reviewText(other.text)]; let left = 0, right = 0;
            while (left < chars.length && left < sibling.length && chars[left] === sibling[left]) left++;
            while (right < chars.length-left && right < sibling.length-left && chars[chars.length-1-right] === sibling[sibling.length-1-right]) right++;
            code.append(chars.slice(0,left).join(""),node("mark","diff-char",chars.slice(left,chars.length-right).join("")),chars.slice(chars.length-right).join(""));
          } else code.textContent = text;
          row.append(code); grid.append(row);
        }
        output.append(grid);
      }
      return;
    }
    const text = reviewText(value);
    output.hidden = !text;
    if (!(["edit","write"].includes(tool)) || text.length > 80000 || text.split("\n",1201).length > 1200) {
      output.textContent = text;
      return;
    }
    output.replaceChildren(...text.split("\n").map(line => node("span", line.startsWith("+") ? "addition" : line.startsWith("-") ? "deletion" : "diff-line",line)));
  }
  // Parse a deliberately small Markdown subset; every fragment goes through textContent.
  function inline(parent, text) {
    const re = /(`[^`\n]+`|\*\*\*[^*\n]+\*\*\*|\*\*[^*\n]+\*\*|~~[^~\n]+~~|\*(?!\s)[^*\n]+?(?<!\s)\*|\[[^\]\n]{1,200}\]\(https?:\/\/[^\s)<>]{1,2048}\))/g;
    let last = 0;
    for (const match of text.matchAll(re)) {
      parent.append(text.slice(last,match.index));
      const token = match[0];
      if (token[0] === "`") parent.append(node("code","",token.slice(1,-1)));
      else if (token.startsWith("***")) {
        const strong = node("strong");
        strong.append(node("em","",token.slice(3,-3)));
        parent.append(strong);
      }
      else if (token.startsWith("**")) parent.append(node("strong","",token.slice(2,-2)));
      else if (token.startsWith("~~")) parent.append(node("del","",token.slice(2,-2)));
      else if (token[0] === "*") parent.append(node("em","",token.slice(1,-1)));
      else {
        const split = token.indexOf("](");
        const link = node("a","",token.slice(1,split));
        link.href = token.slice(split+2,-1);
        link.target = "_blank"; link.rel = "noopener noreferrer";
        parent.append(link);
      }
      last = match.index + token.length;
    }
    parent.append(text.slice(last));
  }
  function tableCells(line) {
    if (!line || !line.includes("|") || /^(?: {4}|\t)|^\s*(?:#{1,6}\s|>\s|[-*+]\s|\d+[.)]\s|`{3,}|~{3,})/.test(line)) return null;
    const source = line.trim(), cells = [];
    let cell = "", start = 0;
    for (let bar = source.indexOf("|"); bar >= 0; bar = source.indexOf("|",start)) {
      let before = bar;
      while (before > start && source[before-1] === "\\") before--;
      const escapes = bar - before;
      cell += source.slice(start,before) + "\\".repeat(Math.floor(escapes / 2));
      start = bar + 1;
      if (escapes % 2) cell += "|";
      else { cells.push(cell.trim()); cell = ""; }
    }
    if (!cells.length) return null;
    cells.push((cell + source.slice(start)).trim());
    if (!cells[0]) cells.shift();
    if (!cells.at(-1)) cells.pop();
    return cells.length ? cells : null;
  }
  function markdownTable(lines, at) {
    const divider = lines[at+1];
    if (!divider || !/^[:| \t-]+$/.test(divider) || !divider.includes("-")) return null;
    const headers = tableCells(lines[at]), rules = tableCells(divider);
    if (!headers || rules?.length !== headers.length || !rules.every(cell => /^:?-+:?$/.test(cell))) return null;
    const align = rules.map(rule => rule.endsWith(":") ? (rule.startsWith(":") ? "center" : "right") : "left");
    const rows = [];
    let end = at + 1, cells;
    while ((cells = tableCells(lines[end+1]))) { rows.push(cells); end++; }
    // Avoid expanding sparse rows into an unbounded rectangular DOM.
    if ((rows.length + 1) * headers.length > 6000) return {el:node("p","plain-answer",lines.slice(at,end+1).join("\n")),end};
    const wrapper = node("div","table-scroll"), table = node("table");
    wrapper.tabIndex = 0; wrapper.setAttribute("role","region"); wrapper.setAttribute("aria-label","回复中的表格");
    function appendRow(section, values, tag) {
      const row = section.insertRow();
      for (let i = 0; i < headers.length; i++) {
        const cell = node(tag);
        cell.dataset.align = align[i];
        if (tag === "th") cell.scope = "col";
        inline(cell,values[i] || ""); row.append(cell);
      }
    }
    appendRow(table.createTHead(),headers,"th");
    const body = table.createTBody();
    for (const values of rows) appendRow(body,values,"td");
    wrapper.append(table);
    return {el:wrapper,end};
  }
  function prose(text, maxChars=65000) {
    const parent = node("div","prose");
    const lines = text.split(/\r?\n/);
    if (lines.length > 2500 || text.length > maxChars) {
      const raw = node("p","plain-answer",text);
      parent.append(raw);
      return parent;
    }
    let paragraph = [], list, listType;
    const flush = () => {
      if (paragraph.length) { const p = node("p"); inline(p,paragraph.join("\n")); parent.append(p); }
      paragraph = []; list = null;
    };
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const fence = /^\s*(?:(`{3,})([^`\n]*)|(~{3,})(.*))$/.exec(line);
      if (fence) {
        flush();
        const block = node("div","code-block"), pre = node("pre"), body = [];
        const marker = fence[1] || fence[3], closing = new RegExp("^" + marker[0] + "{" + marker.length + ",}$");
        while (++i < lines.length && !closing.test(lines[i].trim())) body.push(lines[i]);
        const codeText = body.join("\n");
        const header = node("header");
        header.append(node("span","",(fence[2] || fence[4] || "").trim() || "代码"), copyButton(codeText,"复制代码"));
        block.append(header);
        pre.append(node("code","",codeText)); block.append(pre); parent.append(block);
        continue;
      }
      const table = markdownTable(lines,i);
      if (table) { flush(); parent.append(table.el); i = table.end; continue; }
      const item = /^\s*(?:([-*])|\d+[.)])\s+(.+)/.exec(line);
      if (item) {
        const type = item[1] ? "ul" : "ol";
        if (!list || listType !== type) { flush(); list = node(type); listType = type; parent.append(list); }
        const li = node("li"); inline(li,item[2]); list.append(li); continue;
      }
      if (list) flush();
      const heading = /^(#{1,6})\s+(.+)/.exec(line);
      if (heading || line.startsWith("> ")) {
        flush();
        const el = node(heading ? "h" + Math.min(heading[1].length+1,4) : "blockquote");
        inline(el,heading ? heading[2] : line.slice(2)); parent.append(el);
      } else if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
        flush();
        parent.append(node("hr"));
      } else if (line.trim()) paragraph.push(line);
      else flush();
    }
    flush();
    return parent;
  }
  const toolIcons = {context:"book",list:"folder",search:"search",read:"book",mkdir:"folder",edit:"edit",write:"edit",run:"terminal",command:"terminal",ask_user:"chat"};
  const states = {queued:"待执行",pending:"待批准",running:"执行中",executed:"已完成",cancelled:"已拒绝",
    interrupted:"运行已中止",error:"未成功",failed:"未成功",expired:"已过期",stopped:"已停止"};
  const toolNames = {context:"查看项目概览",list:"列出目录",search:"搜索项目",read:"读取文件",edit:"编辑文件",
    write:"写入文件",move:"移动文件",remove:"移除文件",mkdir:"创建目录",command:"运行本机命令",run:"运行项目任务",
    ask_user:"请你选择",tool_help:"查看工具说明"};
  function inspectButton(title, text, tool="", hunks=null, label="在右侧查看全部") {
    const button = node("button","quiet",label); button.type = "button";
    button.addEventListener("click",() => document.dispatchEvent(new CustomEvent("desk:inspect",{detail:{title,text,tool,hunks}})));
    return button;
  }
  function copyButton(text, label="复制输出") {
    const button = node("button","quiet",label); button.type = "button";
    let resetTimer = null;
    button.addEventListener("click",async () => {
      clearTimeout(resetTimer);
      try {
        if (!navigator.clipboard?.writeText) throw new Error("unavailable");
        await navigator.clipboard.writeText(text);
        button.textContent = "已复制";
        resetTimer = setTimeout(() => { button.textContent = label; }, 1800);
      } catch {
        document.dispatchEvent(new CustomEvent("desk:copy",{detail:{text}}));
        button.textContent = label;
      }
    });
    return button;
  }
  function receiptPreview(text, limit, cls="output") {
    const output = node("pre",cls), lines = text.split("\n");
    if (lines.length <= limit) output.textContent = reviewText(text) || "（无输出）";
    else {
      const half = Math.floor(limit / 2);
      output.classList.add("output-preview");
      output.append(node("span","",reviewText(lines.slice(0,half).join("\n"))),
        node("span","output-gap",`\n… 中间 ${lines.length - half * 2} 行，请在右侧查看 …\n`),
        node("span","",reviewText(lines.slice(-half).join("\n"))));
    }
    return output;
  }
  function receiptDetail(body, row) {
    const lines = row.detail.split("\n").length;
    const changed = ["edit","write","move","remove"].includes(row.tool);
    const output = node("pre","output" + (row.tool === "command" ? " command-source" : ""));
    body.append(node("h3","",row.tool === "command" ? "执行的命令" : "操作预览"));
    if (changed && lines > 300) body.append(receiptPreview(row.detail,300,"output detail-preview"));
    else {detail(output,row.tool,row.detail,row.hunks); body.append(output);}
    if (changed) {
      const actions = node("div","detail-actions");
      actions.append(inspectButton("文件变更" + (row.detail_truncated ? " · 已保留预览" : ""),row.detail,row.tool,row.hunks,
        row.detail_truncated ? "查看已保留 Diff" : "查看完整 Diff"),copyButton(row.detail,"复制变更预览"));
      body.append(actions);
    }
    if (row.detail_truncated) body.append(node("p","history-note","历史预览仅显示部分内容。"));
  }
  function commandStatus(result, state) {
    const interrupted = state === "interrupted" || (result?.cancelled && Object.hasOwn(result,"exit_code"));
    const exit = Number.isInteger(result?.exit_code) ? "退出码 " + result.exit_code : "";
    const duration = Number.isInteger(result?.duration_ms) && result.duration_ms >= 0
      ? (result.duration_ms < 1000 ? `${result.duration_ms}ms` : `${(result.duration_ms / 1000).toFixed(1)}s`) : "";
    const timeout = result?.timeout_seconds ? `执行超时（${result.timeout_seconds} 秒）` : "执行超时";
    const reason = interrupted ? "运行已中止" : result?.timed_out ? timeout : "";
    const authorization = result?.authorization === "git" ? "Git 自动执行"
      : result?.authorization === "allowlist" ? "白名单自动执行" : "";
    return [reason,exit,duration,authorization].filter(Boolean).join(" · ") || states[state] || state;
  }
  function commandView(result, historyClipped=false, requestDetail="") {
    const view = node("div","command-result");
    if (typeof result.output === "string") {
      const output = receiptPreview(result.output,500), actions = node("div","output-actions");
      const long = result.output.split("\n").length > 500;
      view.append(node("h3","","命令输出"),output);
      if (!long) {
        const expand = node("button","quiet","展开全部"); expand.type = "button";
        expand.setAttribute("aria-expanded","false");
        let expansion = null;
        expand.addEventListener("click",() => {
          const before = output.getBoundingClientRect().height;
          expansion?.cancel();
          output.style.removeProperty("max-height");
          const expanded = output.classList.toggle("output-expanded");
          expand.setAttribute("aria-expanded",String(expanded)); expand.textContent = expanded ? "收起输出" : "展开全部";
          const after = output.getBoundingClientRect().height, reduced = matchMedia("(prefers-reduced-motion:reduce)");
          if (reduced.matches || !output.animate || Math.abs(after - before) < 1) return;
          const style = getComputedStyle(document.documentElement), duration = style.getPropertyValue("--dur-base").trim();
          // Lift the height cap only for this transition. The class continues
          // to own the final natural height, including after rapid reversals.
          output.style.maxHeight = "none";
          const animation = output.animate([{height:before + "px"},{height:after + "px"}],{
            duration:(parseFloat(duration) || 210) * (duration.endsWith("s") && !duration.endsWith("ms") ? 1000 : 1),
            easing:style.getPropertyValue("--ease-out").trim() || "cubic-bezier(.22,1,.36,1)"
          });
          expansion = animation;
          const finishReduced = () => {if (reduced.matches && animation.playState !== "idle") animation.finish();};
          reduced.addEventListener("change",finishReduced);
          const finish = () => {
            reduced.removeEventListener("change",finishReduced);
            if (expansion !== animation) return;
            expansion = null; output.style.removeProperty("max-height");
          };
          animation.finished.then(finish,finish);
        });
        actions.append(expand);
      }
      actions.append(inspectButton(historyClipped || result.output_truncated ? "命令输出 · 已保留部分" : "命令输出",result.output),copyButton(result.output));
      view.append(actions);
    } else if (result.error || result.message) {
      view.append(node("p","command-message",reviewText(result.error || result.message)));
    }
    if (historyClipped) view.append(node("p","","聊天记录仅显示部分输出。"));
    if (result.output_truncated) view.append(node("p","","工具采集的输出已截断。"));
    if (result.cleanup_warning) view.append(node("p","command-message",reviewText(result.cleanup_warning)));
    if (!historyClipped && typeof requestDetail === "string" && requestDetail.includes("\n\n")) {
      const rerun = node("button","quiet rerun-command","重跑此命令"); rerun.type = "button";
      rerun.addEventListener("click",() => {
        const command = requestDetail.split("\n\n").slice(1).join("\n\n");
        const args = {command, cwd: typeof result.cwd === "string" ? result.cwd : "."};
        if (Number.isInteger(result.timeout_seconds)) args.timeout_seconds = result.timeout_seconds;
        document.dispatchEvent(new CustomEvent("desk:rerun",{detail:{text:JSON.stringify({tool:"command",args})}}));
      });
      view.append(rerun);
    }
    if (Number.isInteger(result.exit_code) && result.exit_code !== 0 && !result.cancelled) {
      const investigate = node("button","quiet investigate-command","把报错发给 Gemini 追查源码"); investigate.type = "button";
      investigate.addEventListener("click",() => {
        const flags = [historyClipped ? "聊天记录仅保留部分输出。" : "", result.output_truncated ? "工具采集的输出已截断。" : "",
          result.timed_out ? "命令执行超时。" : ""].filter(Boolean).join("\n");
        const text = `请根据这次本机命令的真实结果追查相关源码并提出修复方案。\n\n${requestDetail ? "执行记录：\n" + requestDetail + "\n\n" : ""}退出码 ${result.exit_code}\n${flags ? flags + "\n" : ""}命令输出：\n${result.output || result.error || result.message || "（无输出）"}`;
        document.dispatchEvent(new CustomEvent("desk:investigate",{detail:{text}}));
      });
      view.append(investigate);
    }
    return view;
  }
  function directoryRows(entries) {
    const list = node("ul","directory-entries");
    for (const entry of entries) {
      const dir = entry.type === "dir";
      const row = node("li","directory-entry"), name = node("bdi","",reviewText(entry.name));
      row.dataset.type = entry.type;
      row.append(icon(dir ? "folder" : "file"), name, node("small","",dir ? "子目录" : "文件"));
      list.append(row);
    }
    return list;
  }
  function directoryRecovery(path) {
    const box = node("div","directory-recovery"), button = node("button","secondary","在本机查看目录");
    button.type = "button"; button.dataset.directoryPath = path;
    box.append(button);
    return box;
  }
  function directoryView(result, historyClipped=false) {
    const panel = node("section","directory-result");
    const heading = node("div","directory-heading");
    heading.append(node("h3","","目录内容"));
    panel.append(heading);
    const entries = result?.entries;
    if (!Array.isArray(entries)) {
      panel.append(node("p","directory-notice","这条记录没有保存子项清单，无法判断目录是否为空。"));
      if (typeof result?.path === "string") panel.append(directoryRecovery(result.path));
      return panel;
    }
    const total = result.entry_count ?? entries.length;
    heading.append(node("span","",`本次返回 ${total} 项`));
    if (entries.length) {
      const maxVisible = 5;
      panel.append(directoryRows(entries.slice(0,maxVisible)));
      if (entries.length > maxVisible) {
        const more = node("details","directory-more");
        const summary = node("summary","",`其余 ${entries.length - maxVisible} 项`);
        summary.prepend(icon("chevron"));
        more.append(summary);
        more.addEventListener("toggle",() => {
          if (more.open && more.childElementCount === 1) more.append(directoryRows(entries.slice(maxVisible)));
        });
        panel.append(more);
      }
    } else {
      const empty = historyClipped ? "历史预览中没有完整条目。" : result.offset > 0 ? "本页没有可见条目。" :
        result.truncated || result.entries_truncated ? "本次扫描未找到可见条目。" : "此目录没有可见条目。";
      panel.append(node("p","directory-empty",empty));
    }
    if (Number.isInteger(result.next_offset)) panel.append(node("p","directory-notice","下一页目录清单的 offset 为 " + result.next_offset + "。"));
    if (result.scan_truncated || result.truncated && result.next_offset == null || result.entries_truncated)
      panel.append(node("p","directory-notice","已达到目录扫描或返回数量上限，可能还有其他条目。"));
    if (historyClipped) panel.append(node("p","directory-notice",`聊天记录仅保留 ${entries.length} 项，可在原聊天查看本次返回的条目。`));
    return panel;
  }

  function discoveryView(result, clipped=false) {
    const view = node("section","discovery-result");
    if (Array.isArray(result.matches)) {
      view.append(node("h3","",`本页命中 ${result.match_count ?? result.matches.length} 项`));
      for (const hit of result.matches) {
        const location = hit.line ? `:${hit.line}:${hit.column}` : hit.type === "dir" ? "/" : "";
        view.append(node("code","",reviewText(hit.path) + location));
        if (typeof hit.text === "string") view.append(node("pre","output",reviewText(hit.text)));
      }
      if (Number.isInteger(result.next_offset)) view.append(node("p","","下一页 offset 为 " + result.next_offset + "。"));
      if (result.scan_truncated) view.append(node("p","",result.scan_hint || "扫描达到上限，可缩小搜索目录后重试。"));
      if (result.skipped) view.append(node("p","",`已跳过 ${result.skipped} 项。`));
    } else {
      for (const file of result.files) {
        const block = node("details","context-data");
        block.append(node("summary","",reviewText(file.path) + (file.error ? " · 未读取" : " · 第 " + file.start + " 行起")),
          node("pre","output",reviewText(file.error ?? file.text) || "（本页为空）"));
        if (file.next_offset_bytes != null) block.append(node("p","","可从字节偏移 " + file.next_offset_bytes + " 续读。"));
        else if (file.next_start) block.append(node("p","","可从第 " + file.next_start + " 行续读。"));
        view.append(block);
      }
    }
    if (clipped) {
      const note = result.file_count > result.files?.length
        ? `聊天记录保留了 ${result.files.length} / ${result.file_count} 项文件结果。` : "聊天记录仅保留部分结果。";
      view.append(node("p","",note));
    }
    return view;
  }

  function pathOnlyValue(text) {
    const value = text.trim();
    const fenced = /^(`{3,}|~{3,})(?:json|python|text)?[^\S\r\n]*\r?\n([\s\S]*?)\r?\n\1$/i.exec(value);
    const source = (fenced ? fenced[2] : value).trim();
    if (!source.startsWith("{")) return null;
    try {
      const data = JSON.parse(source);
      const item = Object.keys(data).length === 1 && data.result ? data.result : data;
      if (typeof item?.path !== "string") return null;
      const keys = Object.keys(item);
      return keys.length === 1 || (keys.length === 2 && item.tool === "list") ? item.path : null;
    } catch {
      // Recognize just this literal; never evaluate model text as Python or JS.
      return /^\{\s*'path'\s*:\s*'([^'\\\r\n]*)'\s*\}$/.exec(source)?.[1] ?? null;
    }
  }

  // Serialize only nodes built by our Markdown renderer. The source never
  // enters an HTML parser. Omit Desk controls and keep table styling portable.
  function clipboardContent(text) {
    // Copying is user initiated and the source endpoint already bounds answers
    // to 256 KiB. Keep the renderer's line and expanded cell limits.
    const body = prose(text,256*1024), limited = !!body.querySelector(".plain-answer");
    for (const wrapper of body.querySelectorAll(".table-scroll,.code-block")) {
      wrapper.replaceWith(wrapper.querySelector("table,pre"));
    }
    for (const cell of body.querySelectorAll("th,td")) {
      cell.style.textAlign = cell.dataset.align;
      cell.style.border = "1px solid #bac1cd"; cell.style.padding = "4px 8px";
    }
    for (const paragraph of body.querySelectorAll("p")) {
      if (paragraph.classList.contains("plain-answer")) {paragraph.replaceWith(node("pre","",paragraph.textContent)); continue;}
      for (const child of [...paragraph.childNodes]) {
        if (child.nodeType !== Node.TEXT_NODE || !child.data.includes("\n")) continue;
        const fragment = document.createDocumentFragment();
        for (const [i,line] of child.data.split("\n").entries()) {
          if (i) fragment.append(node("br"));
          fragment.append(line);
        }
        child.replaceWith(fragment);
      }
    }
    return {html:body.innerHTML,limited};
  }

  function requestWarning(reason, command) {
    const warning = node("div","tool-format-error" + (command ? " command-format-error" : ""));
    warning.setAttribute("role","note");
    warning.append(icon("warning"),node("p","",reviewText(reason)));
    return warning;
  }
  function originalRequest(row, bridge, loadSource) {
    const disclosure = node("details","request-original"), output = node("pre","answer-raw",row.raw_request);
    const status = node("p","history-note"), copy = node("button","quiet","复制原文");
    status.setAttribute("role","status");
    copy.type = "button"; copy.dataset.copyRequestRaw = ""; copy.disabled = !!row.raw_truncated;
    disclosure.append(node("summary","","查看原文"),output,status,copy);
    let loading = false;
    disclosure.addEventListener("toggle",async () => {
      if (!disclosure.open || !copy.disabled || loading) return;
      loading = true; status.textContent = "正在读取完整原文…";
      try {
        const full = await loadSource(bridge.id,row.id);
        output.textContent = full.text; copy.disabled = false; status.textContent = "";
      } catch (error) {
        status.textContent = "这里只能显示请求原文的开头。" + error.message;
      } finally {loading = false;}
    });
    return disclosure;
  }
  function toolCard(row, bridge, loadSource) {
    const card = node("details","tool-card"), summary = node("summary","tool-summary"), glyph = node("span","tool-icon");
    glyph.append(icon(toolIcons[row.tool] || "file"));
    const badge = node("span","tool-status"), arrow = node("span","disclose"), body = node("div","tool-body");
    badge.dataset.state = row.state;
    let result;
    try { result = JSON.parse(row.result).result; } catch { /* A shortened result remains available as plain text. */ }
    let title = row.title && row.title !== row.tool ? row.title : toolNames[row.tool] || row.tool;
    if (row.tool === "read" && (!row.title || row.title === "read")) {
      title = typeof result?.path === "string" ? "读取文件 · " + result.path
        : Array.isArray(result?.files) ? "批量读取文件" : "读取文件";
    }
    const error = row.tool_error || row.command_error;
    const entries = Array.isArray(result?.entries) ? result.entries : null;
    const listed = row.state === "executed" && (row.tool === "list" || (row.tool === "context" && entries));
    if (listed) card.dataset.directory = "true";
    if (listed && entries && typeof result.path === "string") card.dataset.listedPath = result.path;
    const processTool = row.tool === "run" || row.tool === "command";
    const status = error ? (result?.code === "tool_preview_error" ? "预览未通过" : "请求格式错误")
      : listed ? (entries ? `已列出 ${result.entry_count ?? entries.length} 项` : "清单缺失")
      : row.tool === "read" && Array.isArray(result?.files) ? `已读取 ${result.read_count}/${result.file_count ?? result.files.length} 项`
      : row.tool === "ask_user" && row.state === "pending" ? "待回答"
      : row.tool === "ask_user" && row.state === "executed" ? "已回答"
      : row.tool === "ask_user" && row.state === "cancelled" ? "已取消"
      : processTool ? commandStatus(result,row.state) : states[row.state] || row.state;
    if (processTool && Number.isInteger(result?.exit_code)) {
      const stamp = node("span","exit-stamp","exit " + result.exit_code);
      stamp.setAttribute("role","status"); stamp.setAttribute("aria-label",status);
      stamp.dataset.outcome = result.cancelled ? "stopped" : result.exit_code === 0 && !result.timed_out ? "pass" : "fail";
      badge.append(node("span","sr-only",status),stamp);
      if (Number.isInteger(result.duration_ms) && result.duration_ms >= 0) {
        const dur = result.duration_ms < 1000 ? `${result.duration_ms}ms` : `${(result.duration_ms / 1000).toFixed(1)}s`;
        badge.append(node("span","command-duration",dur));
      }
      if (result.timed_out) badge.append(node("span","command-outcome","已超时"));
      else if (result.cancelled) badge.append(node("span","command-outcome","已中止"));
      if (["git","allowlist"].includes(result.authorization)) badge.append(node("span","command-authorization",result.authorization === "git" ? "Git 自动执行" : "白名单自动执行"));
      card.dataset.outcome = stamp.dataset.outcome;
    } else badge.append(icon(row.state === "executed" ? "check" : error || ["error","failed"].includes(row.state) ? "warning" : "clock"),status);
    arrow.append(icon("chevron"));
    summary.append(glyph,node("span","tool-name",reviewText(title)),badge,arrow);
    card.append(summary,body);
    if (row.detail && !listed && !error && row.tool !== "ask_user") {
      receiptDetail(body,row);
    }
    if (error) {
      card.dataset.requestError = "true";
      body.append(requestWarning(error,row.tool === "command" || !!row.command_error));
      if (typeof row.raw_request === "string") body.append(originalRequest(row,bridge,loadSource));
    } else if (listed) {
      body.append(directoryView(result,row.result_truncated));
      if (row.tool === "context") {
        const data = node("details","context-data");
        data.append(node("summary","","项目概览原始结果"),node("pre","output",reviewText(JSON.stringify(result,null,2))));
        body.append(data);
      }
    }
    else if (processTool && result) body.append(commandView(result,row.result_truncated,row.detail));
    else if (Array.isArray(result?.matches) || Array.isArray(result?.files)) body.append(discoveryView(result,row.result_truncated));
    else if (row.tool === "ask_user" && result?.answers) body.append(QuestionForm.resultView(result));
    else if (row.tool === "ask_user" && result?.cancelled) body.append(node("p","",result.message || "已取消这份问卷。"));
    else if (row.tool === "read" && typeof result?.text === "string") {
      const position = Number.isInteger(result.offset_bytes) ? "字节偏移 " + result.offset_bytes : "第 " + result.start + " 行起";
      body.append(node("h3","","文件内容 · " + position),node("pre","output",reviewText(result.text) || "（本页为空）"));
      if (row.result_truncated) body.append(node("p","","工作台仅预览本页的开头。"));
      if (Number.isInteger(result.next_offset_bytes)) body.append(node("p","","下次可从字节偏移 " + result.next_offset_bytes + " 继续读取。"));
      else if (result.next_start) body.append(node("p","","下次可从第 " + result.next_start + " 行继续读取。"));
    }
    else if (row.result) {
      const raw = result?.error ?? (result ? JSON.stringify(result,null,2) : row.result);
      body.append(node("h3","","执行结果"),node("pre","output",reviewText(raw) || "（无输出）"));
      if (row.result_truncated) body.append(node("p","","聊天记录仅显示部分输出。"));
      if (result?.output_truncated || result?.truncated) body.append(node("p","","工具采集的输出已截断。"));
    }
    const delivery = error ? {delivered:"错误说明已发回原聊天，可供 Gemini 修正请求。",pending:"正在将错误说明发回原聊天。",undelivered:"错误说明未能发回原聊天。",unconfirmed:"错误说明是否送达尚未确认，请核对原聊天。"}
      : {delivered:"已自动回传至 Gemini 聊天",pending:"正在回传结果",undelivered:"结果未回传",unconfirmed:"结果是否送达尚未确认，请核对原聊天。"};
    if (row.delivery) body.append(node("p","delivery-note",delivery[row.delivery]));
    if (bridge && result?.checkpoint_id && row.state === "executed") {
      const undo = node("button","quiet checkpoint-action","回退此步"); undo.type = "button"; undo.dataset.undoCheckpoint = result.checkpoint_id; body.append(undo);
    }
    if (!body.childNodes.length) body.append(node("p","","正在等待操作详情。"));
    return card;
  }
  const cache = new Map();
  let scope;
  // Keep disclosure choices across acknowledgements, polling and reloads in this tab.
  // Save only opaque row IDs and booleans. A new chat starts with fresh choices.
  const preferenceKey = "gemini-local-desk.disclosures";
  let choices = {};
  function loadChoices(id) {
    try {
      const saved = JSON.parse(sessionStorage.getItem(preferenceKey));
      return id && saved?.bridge === id ? saved.choices || {} : {};
    } catch { return {}; }
  }
  document.getElementById("messages").addEventListener("click", event => {
    const details = event.target.closest("summary")?.parentElement;
    if (!details?.matches(".tool-card,.directory-more,.readonly-group") || !scope) return;
    const id = details.dataset.groupKey || details.closest("[data-message-id]").dataset.messageId;
    const key = details.matches(".readonly-group") ? "group" : details.matches(".tool-card") ? "card" : "more";
    (choices[id] ??= {})[key] = !details.open;
    try { sessionStorage.setItem(preferenceKey,JSON.stringify({bridge:scope,choices})); } catch { /* Memory still works. */ }
  });
  const allowedTools = new Set(["context","list","search","read","write","edit","move","remove","command","ask_user","tool_help"]);
  function embeddedToolJson(text) {
    const blocks = [...text.matchAll(/^[ \t]*(```+|~~~+)(?:json)?[ \t]*\r?\n([\s\S]*?)\r?\n[ \t]*\1[ \t]*$/gmi)];
    if (blocks.length !== 1) return null;
    if (blocks[0][0].trim() === text.trim()) return null;
    const raw = blocks[0][2].trim();
    if (!raw || raw.length > 64 * 1024) return null;
    try {
      const parsed = JSON.parse(raw);
      const isCall = item => !!item && typeof item === "object" && !Array.isArray(item) &&
        typeof item.tool === "string" && allowedTools.has(item.tool) &&
        !!item.args && typeof item.args === "object" && !Array.isArray(item.args);
      if (isCall(parsed) || (Array.isArray(parsed) && parsed.length >= 2 && parsed.length <= 8 && parsed.every(isCall))) return raw;
    } catch {}
    return null;
  }
  function assistantRow(el, message, bridge, loadSource) {
    const text = typeof message.text === "string" ? message.text : "";
    const error = message.tool_error || message.command_error;
    const isCommand = !!message.command_error || message.tool_name === "command";
    const label = node("div","author"), body = node("div","answer-body");
    label.append(node("i","avatar-spark"),"Gemini",node("small","",bridge?.kind === "mac" ? "来自 Mac App" : "来自原网页聊天"));
    const note = node("p","history-note"), actions = node("div","answer-actions");
    note.setAttribute("role","status");
    const toggle = node("button","quiet"), save = node("button","quiet","保存为 .md");
    toggle.type = save.type = "button"; save.dataset.saveMarkdown = message.id; save.prepend(icon("file"));
    const copyRaw = error ? node("button","quiet","复制原文") : null;
    if (copyRaw) {copyRaw.type = "button"; copyRaw.dataset.copyRequestRaw = "";}
    let raw = false, full = null, loading = null;
    const path = message.text_truncated || error ? null : pathOnlyValue(text);
    const rawBlock = value => node("pre","answer-raw",value);
    function show(wantRaw) {
      raw = wantRaw;
      body.hidden = !!error && !raw;
      note.textContent = message.text_truncated && (!raw || full === null) ? "此回复仅显示部分内容。" : "";
      try {
        if (body.hidden) body.replaceChildren();
        else body.replaceChildren(raw ? rawBlock(full ?? text) :
          path !== null && text.trim().startsWith("{") ? node("pre","output",text) : prose(text));
      } catch {
        raw = true; body.replaceChildren(rawBlock(full ?? text));
        note.textContent = "这条回复的排版暂不可用，已显示原文。";
      }
      toggle.textContent = raw ? (error ? "收起原文" : "显示排版") : "查看原文";
      if (copyRaw) {
        toggle.setAttribute("aria-expanded",String(raw));
        copyRaw.hidden = !raw;
        copyRaw.disabled = !!message.text_truncated && full === null;
      }
      if (raw && message.text_truncated && full === null && !loading) {
        note.textContent = "正在读取完整原文…";
        loading = loadSource(bridge.id,message.id).then(reply => {
          full = reply.text;
          if (raw) {
            body.replaceChildren(rawBlock(full)); note.textContent = "";
            if (copyRaw) copyRaw.disabled = false;
          }
        }).catch(error => {
          if (raw) note.textContent = "这里只能显示已保留的原文片段。" + error.message;
        }).finally(() => {loading = null;});
      }
    }
    toggle.onclick = () => show(!raw);
    show(false); el.append(label,body);
    if (error) {
      body.before(requestWarning(error,isCommand),node("p","history-note","自动纠错已暂停。你可以核对原文，再让 Gemini 修正请求。"));
      const group = node("div","request-retry"), button = node("button","secondary",isCommand ? "让 Gemini 重发命令" : "让 Gemini 修正工具请求");
      button.type = "button"; button.dataset.resendRequest = message.id;
      group.hidden = true;
      group.append(button);
      el.append(group);
    }
    if (path !== null) el.append(node("p","directory-hint","这条回复只包含路径。"),directoryRecovery(path));
    if (bridge?.kind === "mac" && /^\s*\[(?:非文本内容|表格)\]\s*$/m.test(text)) {
      el.append(node("p","history-note","这条回复含有只能在 Gemini Mac App 中查看的内容。回到原聊天查看后，可在工作台继续提问。"));
    }
    if (message.text_truncated || error || /[|`]|^#{1,6}\s/m.test(text) || raw) actions.append(toggle);
    if (copyRaw) actions.append(copyRaw);
    const embedded = !error && !message.text_truncated && bridge ? embeddedToolJson(text) : null;
    if (embedded) {
      const recover = node("button","quiet","按工具请求预览");
      recover.type = "button";
      recover.dataset.previewToolJson = embedded;
      actions.append(recover);
    }
    const copy = node("button","quiet","复制"), status = node("span","copy-answer-status");
    copy.type = "button"; copy.dataset.copyAnswer = ""; status.setAttribute("role","status");
    actions.prepend(copy); if (bridge) actions.append(save); else copy.disabled = true; actions.append(status); el.append(note,actions);
  }
  function render(messages, bridge, loadSource) {
    const container = document.getElementById("messages");
    if (scope !== bridge?.id) { cache.clear(); container.replaceChildren(); scope = bridge?.id; choices = loadChoices(scope); }
    const currentIds = new Set();
    const existingGroups = new Map();
    for (const group of container.querySelectorAll(":scope > .readonly-group")) {
      existingGroups.set(group.dataset.groupKey, group);
    }
    for (const m of messages) {
      currentIds.add(m.id);
      const signature = JSON.stringify(m);
      let cached = cache.get(m.id);
      if (cached?.signature === signature) continue;
      const el = node("article","message " + (m.role === "tool" ? "tool-entry" : m.role + "-message"));
      el.dataset.messageId = m.id; el.dataset.role = m.role;
      if (m.state) el.dataset.state = m.state;
      if (m.role === "tool") el.dataset.tool = m.tool;
      if (m.preview_id) el.dataset.previewId = m.preview_id;
      if (m.role === "user") {
        el.append(node("div","user-bubble",m.text));
        if (m.state && m.state !== "sent") {
          const pending = m.state === "queued";
          const status = node("p","message-state",pending ? "正在发送" : "送达未确认，请核对原聊天");
          if (!pending) {
            const restore = node("button","quiet","取回草稿");
            restore.dataset.restore = m.id;
            status.append(restore);
          }
          el.append(status);
        }
      } else if (m.role === "assistant") {
        try {assistantRow(el,m,bridge,loadSource);}
        catch {
          el.replaceChildren(node("pre","answer-raw",m.text),node("p","history-note","这条回复的排版暂不可用，已显示原文。"));
        }
      } else if (m.role === "tool") {
        let card;
        try {card = toolCard(m,bridge,loadSource);}
        catch {
          card = node("details","tool-card");
          card.append(node("summary","tool-name","工具回执 · 查看原文"),node("pre","output",m.result || m.detail || m.text));
        }
        const previous = cached?.el.querySelector(".tool-card");
        const newlyDetailed = (card.dataset.directory && !previous?.dataset.directory) || (card.dataset.requestError && !previous?.dataset.requestError);
        card.open = choices[m.id]?.card ?? (!!newlyDetailed || !!previous?.open);
        const raw = card.querySelector(".request-original");
        if (raw && previous?.querySelector(".request-original")?.open) raw.open = true;
        const more = card.querySelector(".directory-more");
        if (more) more.open = choices[m.id]?.more ?? !!previous?.querySelector(".directory-more")?.open;
        el.append(card);
      } else el.textContent = m.text;
      if (cached) cached.el.replaceWith(el);
      else container.append(el);
      cache.set(m.id,{signature,el});
    }
    for (const [id,entry] of cache) if (!currentIds.has(id)) { entry.el.remove(); cache.delete(id); delete choices[id]; }
    const isReadonlyRow = el => el.dataset.role === "tool" && el.dataset.state === "executed" &&
      ["context","list","read","search","tool_help"].includes(el.dataset.tool) && !el.querySelector("[data-request-error=true]");
    const slots = [];
    let run = [];
    const flushRun = () => {
      if (run.length >= 2) slots.push({type:"group",key:run[0].dataset.messageId,els:run});
      else for (const el of run) slots.push({type:"row",el});
      run = [];
    };
    for (const m of messages) {
      const el = cache.get(m.id).el;
      if (isReadonlyRow(el)) run.push(el);
      else { flushRun(); slots.push({type:"row",el}); }
    }
    flushRun();
    const activeGroupKeys = new Set();
    const desiredTop = [];
    for (const slot of slots) {
      if (slot.type === "row") {
        desiredTop.push(slot.el);
      } else {
        activeGroupKeys.add(slot.key);
        let group = existingGroups.get(slot.key), items;
        if (!group) {
          group = node("details","readonly-group");
          group.dataset.groupKey = slot.key;
          group.open = choices[slot.key]?.group ?? false;
          const summary = node("summary");
          items = node("div","readonly-items");
          group.append(summary,items);
        } else {
          items = group.querySelector(".readonly-items");
        }
        const label = `已探索 ${slot.els.length} 项项目资料`;
        if (group.dataset.count !== String(slot.els.length)) {
          group.dataset.count = String(slot.els.length);
          const summary = group.querySelector(":scope > summary");
          summary.replaceChildren(icon("check"),label);
        }
        let itemCursor = items.firstElementChild;
        for (const el of slot.els) {
          if (el === itemCursor) itemCursor = itemCursor.nextElementSibling;
          else items.insertBefore(el,itemCursor);
        }
        desiredTop.push(group);
      }
    }
    let cursor = container.firstElementChild;
    for (const top of desiredTop) {
      if (top === cursor) cursor = cursor.nextElementSibling;
      else container.insertBefore(top,cursor);
    }
    for (const [key,group] of existingGroups) if (!activeGroupKeys.has(key)) group.remove();
  }
  document.querySelectorAll("[data-icon]").forEach(el => el.prepend(icon(el.dataset.icon)));
  return {render, detail, reviewText, directoryView, discoveryView, commandStatus, commandView, clipboardContent};
})();
