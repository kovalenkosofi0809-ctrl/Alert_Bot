@echo off
setlocal
cd /d "%~dp0" || goto failed

if not exist ".env" (
    copy ".env.example" ".env" >nul || goto failed
    echo Fill in BOT_TOKEN in Notepad, save, then run Start.bat again.
    echo Leave ALERTS_TOKEN blank to use the public UkraineAlarm map.
    start "" notepad.exe "%~dp0.env"
    pause
    exit /b 0
)

if not exist ".venv\Scripts\python.exe" (
    where py >nul 2>&1
    if errorlevel 1 (
        python -m venv .venv || goto failed
    ) else (
        py -3 -m venv .venv || goto failed
    )
)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt || goto failed
".venv\Scripts\python.exe" -X utf8 main.py || goto failed
exit /b 0

:failed
echo.
echo MyDefence stopped. See the error above.
pause
exit /b 1
