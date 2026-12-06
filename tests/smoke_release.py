"""Run the downloaded-file workflow from a directory outside the source checkout."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zipfile import ZipFile


def main():
    archive = (Path(__file__).resolve().parents[1] / "dist/gemini-local-desk.pyz").resolve()
    with ZipFile(archive) as app:
        for module in ("desktop", "mac_chat", "mac_ax", "relay", "context", "search", "chat", "diagnostics", "allowlist", "routes"):
            assert f"localdesk/{module}.py" in app.namelist(), module
        mark = app.read("localdesk/static/brand.png")
        assert mark.startswith(b"\x89PNG\r\n\x1a\n")
        assert int.from_bytes(mark[16:20], "big") >= 16 and int.from_bytes(mark[20:24], "big") >= 16
    with ZipFile(archive.with_name("gemini-local-desk-extension.zip")) as ext:
        manifest = json.loads(ext.read("manifest.json"))
        for asset in (manifest["background"]["service_worker"], "watcher.js", "pages.js"):
            assert ext.read(asset), asset
    with ZipFile(archive.with_name("gemini-local-desk-mac.zip")) as mac:
        assert mac.read(archive.name) == archive.read_bytes()
        assert (mac.getinfo("选择项目并启动.command").external_attr >> 16) & 0o100
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "示例项目"
        root.mkdir()
        (root / "sample.txt").write_text("standalone ✓", encoding="utf-8")
        (root / "README.md").write_text("灯塔换班排班表", encoding="utf-8")
        settings = root / "settings.py"
        settings.write_bytes(b"SHIFTS = 12\nUNITS = 'hours'\n")
        config = Path(tmp) / "tasks.json"
        check = "from pathlib import Path\nexec(Path('settings.py').read_text())\nassert SHIFTS == 18 and UNITS == 'days'\nprint('verified')"
        config.write_text(json.dumps({"check": [sys.executable, "-I", "-c", check]}))
        child = subprocess.Popen([sys.executable, "-I", str(archive), str(root),
                                  "--no-browser", "--tasks", str(config)],
                                 cwd=tmp, stdout=subprocess.PIPE, encoding="utf-8",
                                 env={**os.environ, "HOME": tmp, "USERPROFILE": tmp})
        try:
            link = next(line.strip() for line in child.stdout if line.startswith("http://127."))
            parsed = urlsplit(link)
            origin = "http://" + parsed.netloc

            def api(action, body):
                req = Request(origin + "/api/" + action, data=json.dumps(body).encode("ascii"),
                              headers={"Origin": origin, "Content-Type": "application/json",
                                       "X-Desk-Token": parsed.fragment})
                with urlopen(req, timeout=5) as response:
                    return json.load(response)

            for resource in ("/", "/style.css", "/app.js", "/chat.js", "/questions.js", "/pairing.js", "/stream.js", "/brand.png"):
                with urlopen(origin + resource, timeout=5) as response:
                    body = response.read()
                    assert body, resource
                    if resource == "/brand.png":
                        assert response.headers.get_content_type() == "image/png"
                        assert body == mark
            sse_req = Request(origin + "/api/events", headers={"X-Desk-Token": parsed.fragment})
            with urlopen(sse_req, timeout=5) as sse:
                assert "text/event-stream" in sse.headers.get("Content-Type", "")
                first_event = sse.readline().decode("utf-8")
                assert first_event.startswith("data: "), first_event
            legacy, = api("session", {})["allowlist"]
            assert legacy["source"] == "legacy_task"
            api("policy", {"mode": "ask"})
            request = {"tool": "read", "args": {"path": "sample.txt"}}
            preview = api("preview", {"text": json.dumps(request)})
            result = api("execute", {"id": preview["id"]})
            assert result["result"]["text"] == "standalone ✓"
            report = api("diagnostics/export", {})
            assert report["schema_version"] == 1 and report["scope"] == "session"
            assert any(event["code"] == "executed" and event.get("tool") == "read" for event in report["events"])
            assert str(root) not in json.dumps(report, ensure_ascii=False) and parsed.fragment not in json.dumps(report)
            assert api("overview", {})["mode"] == "ask"
            api("policy", {"mode": "read"})
            question = "介绍下这个项目是做什么的？"
            first = api("bridge/start", {"kind": "web", "question": question})
            assert first["prompt"].endswith(question) and "灯塔换班排班表" in first["prompt"]
            bridge = first["id"]
            received = api("bridge/request", {"bridge": bridge, "id": "first",
                                              "text": json.dumps(request)})
            assert json.loads(received["reply"])["result"]["text"] == "standalone ✓"
            api("bridge/ack", {"bridge": bridge, "id": "first"})
            assert api("bridge/status", {"bridge": bridge})["state"] == "idle"

            def turn(tool, args, *, approval=False, message=None):
                text = json.dumps({"tool": tool, "args": args})
                key = message or tool
                state = api("bridge/request", {"bridge": bridge, "id": key, "text": text})
                if approval:
                    assert state["state"] == "pending"
                    if tool == "edit":
                        assert "SHIFTS = 12" in state["preview"]["detail"]
                        assert settings.read_bytes() == b"SHIFTS = 12\nUNITS = 'hours'\n"
                    api("execute", {"id": state["preview"]["id"]})
                    state = api("bridge/status", {"bridge": bridge})
                assert state["state"] == "done", state
                result = json.loads(state["reply"])["result"]
                assert "error" not in result, result
                api("bridge/ack", {"bridge": bridge, "id": key})
                return result

            assert '"tool":"tool_help"' in first["prompt"]
            read_help = turn("tool_help", {"tool": "read"})
            example = next(x for x in read_help["examples"] if "files" in x["args"])
            assert example["tool"] == "read"
            found = turn("search", {"glob": "*.py", "mode": "glob"}, message="glob-search")
            assert found["tool"] == "search" and found["mode"] == "glob"
            assert found["matches"] == [{"path": "settings.py", "type": "file"}]
            assert turn("search", {"query": "SETT"})["matches"] == [{"path": "settings.py", "type": "file"}]
            batch = {"files": ["sample.txt", {"path": "settings.py", "start": 2}]}
            result = turn("read", batch, message="batch-read")
            assert result["tool"] == "read"
            files = result["files"]
            assert [f["text"] for f in files] == ["standalone ✓", "UNITS = 'hours'\n"]
            matches = turn("search", {"mode": "content", "query": "SHIFTS", "glob": "*.py"}, message="content-search")
            hit, = matches["matches"]
            assert (hit["path"], hit["line"], hit["text"]) == ("settings.py", 1, "SHIFTS = 12")
            assert turn("read", {"path": "settings.py", "offset_bytes": 0})["text"] == "SHIFTS = 12\nUNITS = 'hours'\n"
            # A batch array runs every item in one round trip and replies once.
            items = [{"tool": "read", "args": {"path": "sample.txt"}},
                     {"tool": "list", "args": {"path": "."}},
                     {"tool": "read", "args": {"path": "absent.md"}}]
            batched = api("bridge/request", {"bridge": bridge, "id": "batch-items", "text": json.dumps(items)})
            assert batched["state"] == "done" and "preview" not in batched
            results = [element["result"] for element in json.loads(batched["reply"])["results"]]
            assert results[0]["text"] == "standalone ✓"
            assert any(entry["name"] == "settings.py" for entry in results[1]["entries"])
            assert results[2].get("error")
            api("bridge/ack", {"bridge": bridge, "id": "batch-items"})
            # A JSON-form command in a batch gets its own review card.
            mixed = [{"tool": "command", "args": {"command": "echo locally-batched", "cwd": "."}},
                     {"tool": "read", "args": {"path": "sample.txt"}}]
            carded = api("bridge/request", {"bridge": bridge, "id": "batch-command", "text": json.dumps(mixed)})
            assert carded["state"] == "pending" and carded["preview"]["tool"] == "command"
            assert carded["preview"]["command"] == "echo locally-batched"
            executed = api("execute", {"id": carded["preview"]["id"]})
            assert executed["state"] == "done", executed
            mixed_results = [element["result"] for element in json.loads(executed["reply"])["results"]]
            assert mixed_results[0]["exit_code"] == 0 and mixed_results[0]["output"].strip() == "locally-batched"
            assert mixed_results[1]["text"] == "standalone ✓"
            api("bridge/ack", {"bridge": bridge, "id": "batch-command"})
            for tool, args in (("find", {"pattern": "*.py"}), ("grep", {"query": "SHIFTS"}), ("read_many", batch)):
                removed = api("bridge/request", {"bridge": bridge, "id": tool,
                                                "text": json.dumps({"tool": tool, "args": args})})
                assert removed["state"] == "done" and "preview" not in removed
                error = json.loads(removed["reply"])["result"]
                assert error["executed"] is False and "未知工具" in error["error"]
                api("bridge/ack", {"bridge": bridge, "id": tool})
            edits = [{"old_text":"SHIFTS = 12","new_text":"SHIFTS = 18"},
                     {"old_text":"UNITS = 'hours'","new_text":"UNITS = 'days'"}]
            for tool, args, hint in (
                ("read", {"path": "sample.txt", "max_lines": 1}, "start、limit"),
                ("edit", {"path": "settings.py", **edits[0]}, "单处修改也写成一项"),
            ):
                key = "legacy-" + tool
                rejected = api("bridge/request", {"bridge": bridge, "id": key,
                                                  "text": json.dumps({"tool": tool, "args": args})})
                error = json.loads(rejected["reply"])["result"]
                assert rejected["state"] == "done" and "preview" not in rejected
                assert error["code"] == "tool_preview_error" and error["executed"] is False and hint in error["error"]
                api("bridge/ack", {"bridge": bridge, "id": key})
            turn("edit", {"path": "settings.py", "edits": edits}, approval=True)
            assert settings.read_bytes() == b"SHIFTS = 18\nUNITS = 'days'\n"
            checked = turn("command", {"command": legacy["command"]}, approval=True, message="check")
            assert checked["exit_code"] == 0 and checked["output"].strip() == "verified"
            api("policy", {"mode": "all"})
            command = turn("command", {"command": "echo locally-approved", "cwd": ".", "timeout_seconds": 45}, approval=True)
            assert command["exit_code"] == 0 and command["output"].strip() == "locally-approved"
            assert command["timeout_seconds"] == 45
            assert not command["cancelled"] and not command["timed_out"]
            rule, = [item for item in api("allowlist/add", {"entry": "git --version"})["allowlist"] if item["source"] != "legacy_task"]
            assert rule["command"] == "git --version" and rule["cwd"] == "."
            allowed = turn("command", {"command": "git --version", "cwd": "."}, message="allowed")
            assert allowed["exit_code"] == 0 and allowed["output"].startswith("git version ")
            assert allowed["authorization"] == "allowlist"
            assert api("allowlist/remove", {"entry": "git --version"})["allowlist"] == [legacy]
            spliced = turn("command", {"command": "echo spliced; echo second"}, approval=True, message="spliced")
            assert spliced["exit_code"] == 0
            questions = [{"id": "format", "question": "如何呈现结果？", "options": ["摘要", "表格"]}]
            asked = api("bridge/request", {"bridge": bridge, "id": "format-choice",
                        "text": json.dumps({"tool": "ask_user", "args": {"questions": questions}})})
            assert asked["state"] == "pending" and asked["preview"]["tool"] == "ask_user"
            choice = api("questions/submit", {"id": asked["preview"]["id"],
                         "answers": {"format": {"selected": ["表格"], "text": "两列"}}})
            assert choice["result"]["answers"]["format"]["text"] == "两列"
            returned = api("bridge/status", {"bridge": bridge})
            assert json.loads(returned["reply"]) == choice
            api("bridge/ack", {"bridge": bridge, "id": "format-choice"})
            api("policy", {"mode": "read"})
            turn("write", {"path": "docs/result.txt", "content": "verified"}, approval=True)
            assert (root / "docs/result.txt").read_bytes() == b"verified"
            listing = turn("list", {"path": "."})
            expected = [{"name": p.name, "type": "dir" if p.is_dir() else "file"}
                        for p in sorted(root.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold()))]
            assert listing["path"] == "." and listing["entries"] == expected and not listing["truncated"]
            api("bridge/answer", {"bridge": bridge, "id": first["question_id"], "text": "灯塔换班检查已通过。"})
            asked = {"bridge": bridge, "id": "follow-up", "text": "文件在哪里？"}
            api("chat/send", asked)
            delivery = api("bridge/status", {"bridge": bridge})["outbound"]
            assert delivery == {"id": asked["id"], "text": asked["text"]}
            api("bridge/delivered", {"bridge": bridge, "id": delivery["id"]})
            api("bridge/answer", {"bridge": bridge, "id": delivery["id"], "text": "在 docs/result.txt。"})
            history = api("chat/history", {})
            assert history["can_send"]
            assert [row["text"] for row in history["messages"][-2:]] == [asked["text"], "在 docs/result.txt。"]
            api("bridge/stop", {"bridge": bridge})
        finally:
            child.terminate()
            child.wait(timeout=5)
            child.stdout.close()


if __name__ == "__main__":
    main()
