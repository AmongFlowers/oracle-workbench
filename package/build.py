"""Build a standalone workbench for the operating system running this script."""

from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request
import tempfile


def prepare_windows_tools(code):
    tools = code / "package" / "tools"
    required = [tools / "7z.exe", tools / "7z.dll"]
    if all(path.is_file() for path in required):
        return required
    tools.mkdir(parents=True, exist_ok=True)
    url = "https://www.7-zip.org/a/7z2606-extra.7z"
    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder) / "7z-extra.7z"
        urllib.request.urlretrieve(url, archive)
        try:
            import py7zr
        except ImportError as exc:
            raise RuntimeError("Windows 构建需要 7-Zip，或安装 py7zr 后再构建。") from exc
        with py7zr.SevenZipFile(archive, mode="r") as bundle:
            bundle.extractall(folder)
        for name, destination in (("7z.exe", required[0]), ("7z.dll", required[1])):
            candidates = list(Path(folder).rglob(name))
            if not candidates:
                raise FileNotFoundError(f"7-Zip 解压组件中没有找到 {name}")
            shutil.copy2(candidates[0], destination)
    return required


code = Path(__file__).resolve().parents[1]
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
elif sys.platform == "win32":
    options.append("--onefile")
    for tool in prepare_windows_tools(code):
        options.extend(["--add-binary", f"{tool};tools"])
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
if sys.platform == "win32":
    from PyInstaller.archive.readers import CArchiveReader
    bundled = {filename.lower() for filename in CArchiveReader(str(code / "release" / f"{name}.exe")).toc}
    for filename in required_runtime:
        if filename not in bundled:
            raise RuntimeError(f"安装程序构建失败：可执行文件中缺少 {filename}")
