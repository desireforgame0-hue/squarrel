@echo off
title SQUARREL Live Arena Server
cd /d "%~dp0"
echo Starting SQUARREL (Python + SQLite + JS)...
echo Open http://localhost:8080 on Windows, or http://YOUR_PC_IP:8080 on Android!
echo Demo login: Phone 9999999999  /  Password squirrel123
python server.py
pause
