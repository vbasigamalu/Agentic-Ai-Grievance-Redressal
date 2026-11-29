@echo off
setlocal
title HackFusion - Launcher

set "ROOT_DIR=%~dp0"
if "%ROOT_DIR:~-1%"=="\" set "ROOT_DIR=%ROOT_DIR:~0,-1%"

echo ============================================================
echo   HackFusion - Agentic AI Grievance Redressal System
echo ============================================================
echo.

REM 1. Ensure .env files exist
if not exist "%ROOT_DIR%\.env" (
    if exist "%ROOT_DIR%\.env.example" (
        copy "%ROOT_DIR%\.env.example" "%ROOT_DIR%\.env" >nul
        echo [INFO] Created .env from .env.example
    )
)

if not exist "%ROOT_DIR%\frontend\.env.local" (
    if exist "%ROOT_DIR%\frontend\.env.local.example" (
        copy "%ROOT_DIR%\frontend\.env.local.example" "%ROOT_DIR%\frontend\.env.local" >nul
        echo [INFO] Created frontend\.env.local from .env.local.example
    )
)

REM 2. Seed SQLite DB + ChromaDB vectors on first run if DB is missing
if not exist "%ROOT_DIR%\backend\grievance_system.db" (
    echo [INFO] First-run setup: seeding database and vector index...
    pushd "%ROOT_DIR%\backend"
    python -m app.db.seed --with-vectors
    popd
)

REM 3. Start FastAPI Backend on port 8000
echo [START] Launching FastAPI Backend (http://localhost:8000)...
start "HackFusion Backend (8000)" cmd /k "cd /d "%ROOT_DIR%\backend" && python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000"

REM 4. Start Next.js Frontend on port 3000
echo [START] Launching Next.js Frontend (http://localhost:3000)...
start "HackFusion Frontend (3000)" cmd /k "cd /d "%ROOT_DIR%\frontend" && npm run dev"

REM 5. Wait briefly and open browser
timeout /t 4 /nobreak >nul
start "" "http://localhost:3000"

echo.
echo Both services are starting in separate windows:
echo   - Citizen Portal:    http://localhost:3000
echo   - Officer Workbench: http://localhost:3000/officer
echo   - Backend API Docs:  http://localhost:8000/docs
echo.
endlocal
