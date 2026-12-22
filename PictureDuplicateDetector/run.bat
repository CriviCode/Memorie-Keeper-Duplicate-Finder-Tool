@echo off
setlocal
cd /d "%~dp0"
if not exist venv (
    python -m venv venv || goto :fail
)
call venv\Scripts\activate.bat || goto :fail
python -m pip install --quiet -r requirements.txt || goto :fail
python main.py
goto :eof
:fail
echo Setup failed. Make sure Python 3.10+ is installed and on your PATH.
pause
