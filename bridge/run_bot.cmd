@echo off
REM Start the SmartHomes Discord bridge. It starts agy acp itself.
cd /d "%~dp0.."
"D:\programs\python\python.exe" bridge\discord_bot.py
pause
