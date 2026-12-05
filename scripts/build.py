"""Build drop-in release artifacts using just the Python standard library."""

import hashlib
import zipapp
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"


def include_app(path):
    return (path.parts[0] == "localdesk" and "__pycache__" not in path.parts
            and (path.suffix in {".py", ".html", ".css", ".js", ".svg", ".png"} or (ROOT / path).is_dir()))


def main():
    DIST.mkdir(exist_ok=True)
    app = DIST / "gemini-local-desk.pyz"
    zipapp.create_archive(ROOT, target=app, main="localdesk.__main__:main",
                          filter=include_app, compressed=True)
    extension = DIST / "gemini-local-desk-extension.zip"
    with zipfile.ZipFile(extension, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ("manifest.json", "pages.js", "register.js", "popup.html", "popup.css", "popup.js",
                     "watcher.js", "worker.js", "README.md"):
            archive.write(ROOT / "extension" / name, name)
    mac_bundle = DIST / "gemini-local-desk-mac.zip"
    with zipfile.ZipFile(mac_bundle, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(app, app.name)
        launcher = ROOT / "scripts" / "选择项目并启动.command"
        info = zipfile.ZipInfo(launcher.name)
        info.create_system = 3
        info.external_attr = 0o100755 << 16
        archive.writestr(info, launcher.read_text(encoding="utf-8").encode("utf-8"))
    artifacts = (app, extension, mac_bundle)
    checksums = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in artifacts]
    (DIST / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="ascii")
    for path in artifacts:
        print(f"{path.name}  {path.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
