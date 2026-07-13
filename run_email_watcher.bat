@echo off
chcp 65001 >nul
cd /d "C:\Users\kfoco\S P\resume-screening"
call venv\Scripts\activate.bat
python scripts\watch_gmail.py
pause
