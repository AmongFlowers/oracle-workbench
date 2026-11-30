"""Build a standalone workbench for the operating system running this script."""

from pathlib import Path
import subprocess
import sys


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
else:
    raise SystemExit("Build requires macOS or Windows.")
subprocess.run([sys.executable, "-m", "PyInstaller", *options,
                str(code / "workbench" / "oracle_workbench.py")], check=True)
