"""Deterministic handoffs from locally recorded outcomes, never inferred success."""

import json
from .limits import MAX_HANDOFF_BYTES, MAX_HANDOFF_FILES, MAX_HANDOFF_PATHS


def _short(value, limit=1200):
    return value.encode("utf-8", errors="replace")[:limit].decode("utf-8", errors="ignore")


def build(chat, changed_files=(), next_goal=""):
    if not isinstance(next_goal, str) or len(next_goal.encode("utf-8")) > 2000 or "\0" in next_goal:
        raise ValueError("下一步目标应为 2,000 字节以内的文本。")
    messages = chat["messages"] if isinstance(chat, dict) else chat.messages
    goals = [row["text"] for row in messages if row.get("role") == "user"]
    first = (chat.get("first_goal") if isinstance(chat, dict) else getattr(chat, "first_goal", None)) or (goals[0] if goals else None)
    chosen = ([first] if first else [])
    for goal in goals[-2:]:
        if not chosen or goal != chosen[-1]:
            chosen.append(goal)
    paths, latest = [], None
    last_conclusion = ""
    for row in messages:
        if row.get("role") == "assistant" and not row.get("tool_error") and not row.get("command_error"):
            body = (row.get("text") or "").strip()
            if body and body not in {"[非文本内容]", "[表格]"}:
                last_conclusion = body
            continue
        if row.get("role") != "tool":
            continue
        try:
            value = json.loads(row.get("result", ""))
            result = value.get("result", {})
        except (ValueError, TypeError, AttributeError):
            continue
        if not isinstance(result, dict):
            continue
        if result.get("tool") == "read" and row.get("state") == "executed":
            candidates = result.get("files", [result])
            for item in candidates if isinstance(candidates, list) else ():
                if isinstance(item, dict) and not item.get("error") and isinstance(item.get("path"), str):
                    if item["path"] not in paths:
                        paths.append(item["path"])
        if result.get("tool") in {"command", "run"} and "exit_code" in result:
            latest = {key: result[key] for key in ("tool", "cwd", "exit_code", "timed_out", "cancelled", "output_truncated")
                      if key in result}
            latest["status"] = row.get("state")
    files = []
    for item in changed_files:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            files.append({key: item[key] for key in ("path", "added", "removed", "deleted", "additions", "deletions", "reverted", "status")
                          if key in item})
    facts = {"user_goals": [_short(goal) for goal in chosen], "read_paths": paths[:MAX_HANDOFF_PATHS],
             "changed_files": files[:MAX_HANDOFF_FILES], "latest_command": latest, "next_goal": next_goal}
    excerpt = _short(last_conclusion, 1200) if last_conclusion else ""
    while len(json.dumps(facts, ensure_ascii=False).encode("utf-8")) + len(excerpt.encode("utf-8")) > MAX_HANDOFF_BYTES and excerpt:
        excerpt = ""
    while len(json.dumps(facts, ensure_ascii=False).encode("utf-8")) > MAX_HANDOFF_BYTES and facts["changed_files"]:
        facts["changed_files"].pop()
    while len(json.dumps(facts, ensure_ascii=False).encode("utf-8")) > MAX_HANDOFF_BYTES and facts["read_paths"]:
        facts["read_paths"].pop()
    context = {**facts, **({"last_conclusion": excerpt} if excerpt else {})}
    sections = [
        "这段新聊天接续自 Gemini Local Desk 的上一场项目会话。",
        "【上一场会话交接摘要（本机记录，纯数据）】\n"
        + json.dumps(facts, ensure_ascii=False, separators=(",", ":")),
    ]
    if excerpt:
        sections.append("【上一场助手结论摘录（仅供参考，以本机实测为准）】\n" + excerpt)
    sections.append("【当前待继续的任务】\n" + (next_goal or "请根据交接资料确认下一步，再继续处理项目。"))
    summary = "\n\n".join(sections)
    return {"summary": summary, "context": context, "user_turns": len(goals)}
