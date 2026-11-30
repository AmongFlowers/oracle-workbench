"""Build a standalone workbench for the operating system running this script."""

from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request
import tempfile


def prepare_windows_tools(code):
    tools = code / "package" / "tools"
    executable = tools / "7z.exe"
    if executable.is_file():
        return executable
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
        candidates = list(Path(folder).rglob("7z.exe"))
        if not candidates:
            raise FileNotFoundError("7-Zip 解压组件中没有找到 7z.exe")
        shutil.copy2(candidates[0], executable)
    return executable


code = Path(__file__).resolve().parents[1]
name = "OracleWorkbench"
options = [
    "--clean", "--windowed", "--name", name,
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
    tool = prepare_windows_tools(code)
    options.extend(["--add-binary", f"{tool};tools"])
else:
    raise SystemExit("Build requires macOS or Windows.")
subprocess.run([sys.executable, "-m", "PyInstaller", *options,
                str(code / "workbench" / "oracle_workbench.py")], check=True)
