@echo off
cd /d "%~dp0"

if not exist "venv\Scripts\activate.bat" (
    echo Создание виртуального окружения venv...
    python -m venv venv
)

start "Ball x Pit - Обучение (train_bot.py)" cmd /k "call venv\scripts\activate.bat && python train_bot.py"
timeout /t 2 /nobreak >nul
start "Ball x Pit - Авто-Лобби (auto_lobby.py)" cmd /k "call venv\scripts\activate.bat && python auto_lobby.py"
