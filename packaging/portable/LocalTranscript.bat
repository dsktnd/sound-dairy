@echo off
rem Local Transcript (portable): starts the processing engine and opens the screen in your browser.
rem Everything runs on this PC. Close this window or press the quit button on the screen to exit.
title Local Transcript
cd /d "%~dp0"
"%~dp0engine\python.exe" -X utf8 -m sound_dairy web %*
if errorlevel 1 pause
