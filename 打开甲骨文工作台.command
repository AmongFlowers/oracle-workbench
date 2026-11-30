#!/bin/zsh
cd -- "${0:A:h}" || exit 1

for oracle_python in /Library/Frameworks/Python.framework/Versions/Current/bin/python3 python3; do
    if "$oracle_python" -c 'import tkinter, cv2, numpy, PIL, fontTools' >/dev/null 2>&1; then
        exec "$oracle_python" -B workbench/oracle_workbench.py
    fi
done

print '找不到可运行工作台的 Python。需要 Tkinter、Pillow、OpenCV、NumPy 和 fontTools。'
read '?按回车关闭窗口。'
exit 1
