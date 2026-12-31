@echo off
setlocal
cd /d "%~dp0"
".venv\Scripts\python.exe" "tools\txt_to_nghitts_voice.py"
if errorlevel 1 (
    echo.
    echo TXT to NGHI-TTS Voice exited with an error.
    pause
)
