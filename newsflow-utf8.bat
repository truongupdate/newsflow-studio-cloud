@echo off
REM NewsFlow AI launcher with UTF-8 encoding
REM This wrapper ensures Python runs in UTF-8 mode on Windows

REM Set UTF-8 code page for console
chcp 65001 >nul 2>&1

REM Set Python UTF-8 mode environment variable
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

REM Launch the application
python -X utf8 -m app_newsflow_legacy.main %*
