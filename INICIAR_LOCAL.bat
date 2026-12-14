@echo off
cd /d "%~dp0"
set /p RADAR_ADMIN_KEY=Crie uma chave de administracao para esta sessao: 
if not defined RADAR_ADMIN_KEY exit /b 1
set RADAR_OPEN_BROWSER=1
python app.py
pause
