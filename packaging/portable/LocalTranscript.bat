@echo off
rem Local Transcript (portable): starts the processing engine and opens the screen in its own window (Microsoft Edge app mode).
rem Everything runs on this PC. Close the screen window or press its quit button to exit. Add --tab to use a normal browser tab.
title Local Transcript
cd /d "%~dp0"
"%~dp0engine\python.exe" -X utf8 -m sound_dairy web %*
if errorlevel 1 pause
