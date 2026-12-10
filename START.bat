@echo off
REM RideCare Coordinator - Windows one-click start
cd /d "%~dp0"
if not exist .venv (
  echo Creating virtual environment...
  py -3 -m venv .venv || python -m venv .venv
)
call .venv\Scripts\activate.bat
pip install -q -r requirements.txt
if not exist .env (
  copy .env.example .env >nul
  echo Created .env - open it and paste your GEMINI_API_KEY, then run START.bat again.
  notepad .env
  pause
  exit /b
)
start "" http://localhost:8000
uvicorn app:app --port 8000
pause
