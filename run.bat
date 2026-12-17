@echo off
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
pip install -r requirements.txt
pip install -U "yt-dlp[default]"
python main.py
pause
