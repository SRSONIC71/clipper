@echo off
setlocal EnableExtensions
title ViceClips Studio - Instalador y Lanzador 1-Clic (Gratis)
cd /d "%~dp0"
echo.
echo ============================================================
echo   VICECLIPS STUDIO (Open Source MIT - por srs71)
echo   Shorts, TikToks y Reels 1080x1920 Gratis en tu PC
echo ============================================================
echo.

set "PY_CMD="
where py >nul 2>nul && (
  for %%V in (3.12 3.13 3.11 3.10) do (
    if "%PY_CMD%"=="" (
      py -%%V --version >nul 2>nul && set "PY_CMD=py -%%V"
    )
  )
  if "%PY_CMD%"=="" (py -3 --version >nul 2>nul && set "PY_CMD=py -3")
)
if "%PY_CMD%"=="" (
  where python >nul 2>nul && (python -c "import sys; assert sys.version_info >= (3,10)" >nul 2>nul && set "PY_CMD=python")
)

if "%PY_CMD%"=="" (
  echo [!] No tienes Python 3.10+ instalado todavia.
  where winget >nul 2>nul
  if %errorlevel%==0 (
    echo [+] Instalando Python 3.12 automaticamente con winget...
    winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
    set "PATH=%LOCALAPPDATA%\Programs\Python\Python312\;%LOCALAPPDATA%\Programs\Python\Python312\Scripts\;%PATH%"
    where py >nul 2>nul && set "PY_CMD=py -3.12"
    if "%PY_CMD%"=="" where py >nul 2>nul && set "PY_CMD=py -3"
    if "%PY_CMD%"=="" where python >nul 2>nul && set "PY_CMD=python"
  )
)

if "%PY_CMD%"=="" (
  echo [X] Instala Python 3.12 desde https://www.python.org/downloads/
  echo     ^(Marca la casilla "Add python.exe to PATH" al instalar^).
  start "" https://www.python.org/downloads/
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/2] Creando entorno limpio .venv con %PY_CMD% ^(solo ocurre la primera vez^)...
  %PY_CMD% -m venv .venv
  if errorlevel 1 (
    echo [X] Error creando .venv.
    pause
    exit /b 1
  )
)

".venv\Scripts\python.exe" -c "import fastapi, uvicorn, cv2, PIL, faster_whisper, yt_dlp" >nul 2>nul
if errorlevel 1 (
  echo [2/2] Instalando o completando dependencias de video e IA ^(espera 1-2 min^)...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>nul
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo [X] No se pudieron instalar todas las dependencias.
    echo     Si usas Windows x64, asegurate de tener Python 3.12 ^(64-bit^): https://www.python.org/downloads/
    pause
    exit /b 1
  )
)

if "%PUBLIC_SESSIONS%"=="" set "PUBLIC_SESSIONS=0"
echo.
echo [OK] Todo listo. Arrancando ViceClips Studio en http://127.0.0.1:8765 ...
echo     No cierres esta ventana mientras uses la app.
start "" /b powershell -NoProfile -Command "for ($i=0; $i -lt 45; $i++) { try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/api/health' -UseBasicParsing -TimeoutSec 2; if ($r.StatusCode -eq 200) { Start-Process 'http://127.0.0.1:8765'; exit 0 } } catch {}; Start-Sleep -Milliseconds 700 }"
".venv\Scripts\python.exe" -m uvicorn backend.app:app --host 127.0.0.1 --port 8765
pause
