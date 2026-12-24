@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
if exist stage1_report.txt del stage1_report.txt
py -3.14-32 -c "1" >nul 2>nul
if errorlevel 1 (python stage1.py) else (py -3.14-32 stage1.py)
if exist stage1_report.txt start "" notepad stage1_report.txt
pause
