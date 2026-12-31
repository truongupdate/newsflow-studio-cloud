@echo off
REM Quick start script for AI Script Generator

echo ========================================
echo    AI Script Generator - Quick Start
echo ========================================
echo.

REM Check if OpenAI key is set
if not defined OPENAI_API_KEY (
    echo [WARNING] OPENAI_API_KEY not set!
    echo.
    echo Set your API key:
    echo   set OPENAI_API_KEY=sk-your-key-here
    echo.
    echo Get your key from: https://platform.openai.com/api-keys
    echo.
    pause
)

echo Starting Streamlit app...
echo.
echo Navigate to: AI Script Generator tab
echo.

streamlit run streamlit_app.py

pause
