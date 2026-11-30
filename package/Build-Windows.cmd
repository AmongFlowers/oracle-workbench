@echo off
setlocal
cd /d "%~dp0"
py -3.13 -m venv .build-venv || goto :failed
".build-venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :failed
".build-venv\Scripts\python.exe" build.py || goto :failed
echo Built ..\release\OracleWorkbench.exe
pause
exit /b 0

:failed
echo Build failed. Check the output above. The build PC needs Python 3.13 with Tcl/Tk.
pause
exit /b 1
