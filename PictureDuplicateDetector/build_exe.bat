@echo off
setlocal
cd /d "%~dp0"

echo ==== Picture Duplicate Detector - build standalone .exe ====

if not exist venv (
    echo Creating virtual environment...
    python -m venv venv || goto :fail
)

call venv\Scripts\activate.bat || goto :fail
python -m pip install --upgrade pip || goto :fail
python -m pip install -r requirements.txt || goto :fail

if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
if exist PictureDuplicateDetector.spec del /q PictureDuplicateDetector.spec

python -m PyInstaller ^
  --noconfirm --clean ^
  --onefile --windowed ^
  --name PictureDuplicateDetector ^
  --hidden-import PIL._tkinter_finder ^
  --hidden-import send2trash.plat_win ^
  --exclude-module scipy ^
  --exclude-module matplotlib ^
  --exclude-module pandas ^
  --exclude-module IPython ^
  main.py || goto :fail

if not exist dist\PictureDuplicateDetector.exe goto :fail

echo.
echo SUCCESS: dist\PictureDuplicateDetector.exe
echo Give that single file to anyone - just double-click it.
pause
goto :eof

:fail
echo.
echo BUILD FAILED. Scroll up for the first error message.
pause
exit /b 1
