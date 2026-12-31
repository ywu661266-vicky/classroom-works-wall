@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Starting Classroom Works Wall...
echo Teacher screen: http://127.0.0.1:8848/
echo Student upload : http://127.0.0.1:8848/u
echo Press Ctrl+C to stop.
python main.py
pause
