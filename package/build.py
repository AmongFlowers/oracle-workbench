"""Build a standalone workbench for the operating system running this script."""

from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request
import tempfile
import tarfile
import os
import plistlib


def prepare_mac_tools(code):
    tools = code / "package" / "tools" / "mac"
    tools.mkdir(parents=True, exist_ok=True)
    executable = tools / "7zz"
    license_file = tools / "License.txt"
    if not (executable.is_file() and license_file.is_file()):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "7zip.tar.xz"
            urllib.request.urlretrieve("https://github.com/ip7z/7zip/releases/download/26.06/7z2606-mac.tar.xz", archive)
            with tarfile.open(archive) as bundle:
                for filename in ("7zz", "License.txt"):
                    with bundle.extractfile(filename) as source, (tools / filename).open("wb") as target:
                        shutil.copyfileobj(source, target)
    executable.chmod(0o755)
    verify_archive_tool(executable)
    return executable, license_file


def verify_archive_tool(executable):
    result = subprocess.run([str(executable), "i"], check=True, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    for archive_format in ("Rar", "Rar5", "zip", "7z"):
        if archive_format not in result.stdout.split():
            raise RuntimeError(f"解压组件不支持 {archive_format}：{executable}")


def prepare_windows_tools(code):
    tools = code / "package" / "tools"
    required = [tools / "7z.exe", tools / "7z.dll"]
    if not all(path.is_file() for path in required):
        installed = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "7-Zip"
        if all((installed / path.name).is_file() for path in required):
            tools.mkdir(parents=True, exist_ok=True)
            for path in required:
                shutil.copy2(installed / path.name, path)
    if all(path.is_file() for path in required):
        verify_archive_tool(required[0])
        return required
    raise FileNotFoundError("Windows 构建需要完整的 7-Zip（7z.exe 和 7z.dll）。")


code = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(code / "workbench"))
from oracle_version import APP_VERSION
name = "OracleWorkbench"
options = [
    "--clean", "--noconfirm", "--windowed", "--name", name,
    "--distpath", str(code / "release"),
    "--workpath", str(code / "package" / "build"),
    "--specpath", str(code / "package" / "build"),
    "--hidden-import", "fontTools.ttLib.tables._g_l_y_f",
    "--hidden-import", "fontTools.ttLib.tables._h_e_a_d",
    "--collect-submodules", "fontTools.ttLib.tables",
]
if sys.platform == "darwin":
    options.extend(["--osx-bundle-identifier", "local.oracleworkbench.app"])
    tool, license_file = prepare_mac_tools(code)
    options.extend(["--add-binary", f"{tool}:tools", "--add-data", f"{license_file}:tools"])
elif sys.platform == "win32":
    options.append("--onefile")
    for tool in prepare_windows_tools(code):
        options.extend(["--add-binary", f"{tool};tools"])
    license_file = code / "package" / "tools" / "License.txt"
    if not license_file.exists():
        installed_license = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "7-Zip" / "License.txt"
        shutil.copy2(installed_license, license_file)
    options.extend(["--add-data", f"{license_file};tools"])
    runtime = code / "package" / "runtime"
    required_runtime = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")
    for filename in required_runtime:
        if not (runtime / filename).is_file():
            raise FileNotFoundError(f"构建缺少 Visual C++ x64 运行库：{runtime / filename}")
    for library in sorted(runtime.glob("*.dll")):
        options.extend(["--add-binary", f"{library};."])
else:
    raise SystemExit("Build requires macOS or Windows.")
subprocess.run([sys.executable, "-m", "PyInstaller", *options,
                str(code / "workbench" / "oracle_workbench.py")], check=True)
if sys.platform == "darwin":
    app = code / "release" / f"{name}.app"
    info_file = app / "Contents" / "Info.plist"
    with info_file.open("rb") as stream:
        info = plistlib.load(stream)
    info.update(CFBundleShortVersionString=APP_VERSION, CFBundleVersion=APP_VERSION)
    with info_file.open("wb") as stream:
        plistlib.dump(info, stream)
    subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True)
if sys.platform == "win32":
    from PyInstaller.archive.readers import CArchiveReader
    bundled = {filename.lower() for filename in CArchiveReader(str(code / "release" / f"{name}.exe")).toc}
    for filename in required_runtime:
        if filename not in bundled:
            raise RuntimeError(f"安装程序构建失败：可执行文件中缺少 {filename}")
