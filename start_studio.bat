@echo off
cd /d "%~dp0"
echo Iniciando GTA 6 Clipper Studio en http://127.0.0.1:8765 ...
start "" http://127.0.0.1:8765
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8765
pause
