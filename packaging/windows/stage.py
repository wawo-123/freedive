"""Build an isolated Windows x64 runtime from the lockfile and embedded CPython."""
from pathlib import Path
from importlib.metadata import distributions
import hashlib
import os
import shutil
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
os.chdir(ROOT)
BUILD = Path("build")
PACKAGES = BUILD / "packages"
STAGE = BUILD / "payload"
PYTHON_SHA = "90b4e5b9898b72d744650524bff92377c367f44bd5fbd09e3148656c080ad907"
WIX_SHA = "6ac824e1642d6f7277d0ed7ea09411a508f6116ba6fae0aa5f2c7daa2ff43d31"


def download(filename, url, sha):
    path = BUILD / filename
    if not path.exists():
        subprocess.run(["curl.exe", "-fsSL", "--retry", "3", url, "-o", str(path)], check=True)
    if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
        raise ValueError("Unexpected checksum for " + str(path))
    return path


def prepare():
    if PACKAGES.exists():
        raise SystemExit("Use a clean build directory for dependency installation")
    subprocess.run(["uv", "export", "--locked", "--no-dev", "--no-emit-project",
                    "--no-emit-package", "pyside6", "--no-emit-package", "pyside6-addons",
                    "--no-emit-package", "pyside6-pdf", "--no-emit-package", "pyside6-webengine",
                    "-o", "build/runtime.txt", "--quiet"], check=True)
    subprocess.run(["uv", "pip", "install", "--python", sys.executable, "--no-deps",
                    "--require-hashes", "--target", str(PACKAGES), "--link-mode", "copy",
                    "-r", "build/runtime.txt"], check=True)


def include(rel):
    parts = rel.parts
    if parts[0] in {"bin", "Scripts", "adodbapi", "isapi"}:
        return False
    if any(x in {"tests", "__pycache__", "demos", "Demos", "test", "examples"} for x in parts):
        return False
    if rel.suffix.lower() in {".pyc", ".pyo", ".pdb", ".pyi", ".lib", ".h", ".hpp", ".whl"}:
        return False
    if rel.name in {"direct_url.json", "uv_cache.json", "uv_build.json", "uv_install.json"}:
        return False
    if parts[0] == "PySide6":
        if len(parts) == 2:
            return (rel.name.startswith(("msvcp", "vcruntime", "concrt", "vcomp")) or
                    rel.name in {"__init__.py", "_config.py", "_git_pyside_version.py", "pyside6.abi3.dll",
                                 "QtGui.pyd", "QtCore.pyd", "QtNetwork.pyd", "QtSvg.pyd", "QtWidgets.pyd",
                                 "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Network.dll", "Qt6Svg.dll"})
        return parts[1] == "plugins" and rel.name in {
            "qwindows.dll", "qoffscreen.dll", "qmodernwindowsstyle.dll", "qico.dll", "qjpeg.dll",
            "qsvg.dll", "qsvgicon.dll", "qwebp.dll", "qschannelbackend.dll", "qcertonlybackend.dll"}
    return True


def copy_tree(source, target, filter_fn):
    for p in source.rglob("*"):
        if p.is_file() and filter_fn(p.relative_to(source)):
            dest = target / p.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, dest)


def stage():
    if STAGE.exists():
        raise SystemExit("Use a fresh build/payload directory")
    archive = download("python.zip", "https://www.python.org/ftp/python/3.13.14/python-3.13.14-embed-amd64.zip", PYTHON_SHA)
    runtime = STAGE / "runtime"
    with zipfile.ZipFile(archive) as z:
        z.extractall(runtime)
    (runtime / "python313._pth").write_text(
        "python313.zip\n.\nLib/site-packages\nimport site\n", encoding="ascii")
    site = runtime / "Lib/site-packages"
    copy_tree(PACKAGES, site, include)
    # The interpreter loads the app-local C++ runtime before importing native extensions.
    for name in ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vcruntime140.dll",
                 "vcruntime140_1.dll", "vcomp140.dll", "concrt140.dll"):
        shutil.copyfile(site / "PySide6" / name, runtime / name)
    (site / "sitecustomize.py").write_text("import sys\nsys.dont_write_bytecode = True\n", encoding="ascii")
    copy_tree(Path("src/freedive"), site / "freedive", lambda p: p.suffix in {".py", ".ico", ".svg"})
    for name in ("LICENSE", "LICENSE-UPSTREAM", "COMMERCIAL.md", "NOTICE.md", "README_WINDOWS.md", "README_WINDOWS_EN.md"):
        shutil.copyfile(name, STAGE / name)
    notes = ["Freedive for Windows (freedive-win) | Third-party software", "",
             "CPython 3.13.14: runtime/LICENSE.txt | https://www.python.org/downloads/release/python-31314/",
             "Third-party licenses take precedence for their respective components.",
             "Qt and PySide6 are dynamically loaded. You may replace them with compatible versions",
             "and reverse engineer for debugging such modifications as permitted by the LGPL.",
             "Qt source: https://download.qt.io/archive/qt/",
             "PySide6 source: https://code.qt.io/cgit/pyside/pyside-setup.git/",
             "PyAV and FFmpeg builds: https://github.com/PyAV-Org/pyav-ffmpeg",
             "See runtime/Lib/site-packages for distribution metadata and license files.", ""]
    for dist in sorted(distributions(path=[str(site)]), key=lambda d: d.name.lower()):
        info = dist.metadata
        license_type = info.get("License-Expression") or info.get("License") or "See package notices"
        notes.append(f"{dist.name} {dist.version} | {license_type.splitlines()[0][:100]} | https://pypi.org/project/{dist.name}/{dist.version}/")
    (STAGE / "THIRD-PARTY.txt").write_text("\n".join(notes), encoding="utf-8-sig")
    compile_launcher()
    clean = dict(os.environ, PYTHONPATH="", PYTHONHOME="", PYTHONNOUSERSITE="1", HF_HUB_OFFLINE="1")
    subprocess.run([str(runtime / "python.exe"), "-B", "-c",
                    "from freedive.winapp import main; import win32gui, win32api, pythoncom, win32security, "
                    "uiautomation, winrt.windows.media.ocr, numpy, sounddevice, aec_audio_processing, "
                    "faster_whisper, onnxruntime, pyaudiowpatch, mss, pypinyin, PIL, edge_tts, aiohttp, freedive.cli;"
                    "print('Windows runtime OK')"], check=True, env=clean)


def compile_launcher():
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(csc), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    f"/out:{ROOT / 'build/payload/Freedive.exe'}",
                    f"/win32icon:{ROOT / 'src/freedive/winapp/assets/freedive.ico'}",
                    str(ROOT / "packaging/windows/Launcher.cs")], check=True)


if __name__ == "__main__":
    BUILD.mkdir(exist_ok=True)
    if "--reuse-packages" not in sys.argv:
        prepare()
    stage()

