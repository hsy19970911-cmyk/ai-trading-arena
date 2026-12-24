@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
if exist stage2_prep_report.txt del stage2_prep_report.txt
py -3.14-32 -c "1" >nul 2>nul
if errorlevel 1 (python stage2_prep.py %1) else (py -3.14-32 stage2_prep.py %1)
if exist stage2_prep_report.txt start "" notepad stage2_prep_report.txt
pause
