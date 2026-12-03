"""Run the downloaded-file workflow from a directory outside the source checkout."""
import json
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
        for module in ("desktop", "mac_chat", "mac_ax", "relay"):
            assert f"localdesk/{module}.py" in app.namelist(), module
    with ZipFile(archive.with_name("gemini-local-desk-extension.zip")) as ext:
        manifest = json.loads(ext.read("manifest.json"))
        for asset in (manifest["background"]["service_worker"], "watcher.js", "pages.js"):
            assert ext.read(asset), asset
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "示例项目"
        root.mkdir()
        (root / "sample.txt").write_text("standalone ✓", encoding="utf-8")
        child = subprocess.Popen([sys.executable, "-I", str(archive), str(root), "--no-browser"],
                                 cwd=tmp, stdout=subprocess.PIPE, encoding="utf-8")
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

            for resource in ("/", "/style.css", "/app.js"):
                with urlopen(origin + resource, timeout=5) as response:
                    assert response.read(), resource
            request = {"tool": "read", "args": {"path": "sample.txt"}}
            preview = api("preview", {"text": json.dumps(request)})
            result = api("execute", {"id": preview["id"]})
            assert result["result"]["text"] == "standalone ✓"
            assert api("overview", {})["mode"] == "ask"
            api("policy", {"mode": "read"})
            bridge = api("bridge/start", {"kind": "web"})["id"]
            received = api("bridge/request", {"bridge": bridge, "id": "first",
                                              "text": json.dumps(request)})
            assert json.loads(received["reply"])["result"]["text"] == "standalone ✓"
            api("bridge/ack", {"bridge": bridge, "id": "first"})
            assert api("bridge/status", {"bridge": bridge})["state"] == "idle"
            api("bridge/stop", {"bridge": bridge})
        finally:
            child.terminate()
            child.wait(timeout=5)
            child.stdout.close()


if __name__ == "__main__":
    main()
