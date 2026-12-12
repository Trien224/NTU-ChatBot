@echo off
title NTU EduBot - He thong AI Tra cuu Quy che Hoc vu NTU

setlocal enabledelayedexpansion

:: 1. Dinh nghia duong dan goc
set "ROOT_DIR=%~dp0"
set "BACKEND_DIR=%ROOT_DIR%backend"
set "VENV_DIR=%ROOT_DIR%.venv"
set "PYTHON_EXE=%VENV_DIR%\Scripts\python.exe"
set "UVICORN_EXE=%VENV_DIR%\Scripts\uvicorn.exe"

:: Dam bao module app luon duoc tim thay trong sys.path
set "PYTHONPATH=%BACKEND_DIR%;%PYTHONPATH%"

echo =====================================================================
echo              DAI HOC NGUYEN TRAI - HE THONG AI NTU EDUBOT
echo         Tra cuu Quy che Hoc vu ^& Dao tao Tin chi (RAG Pipeline)
echo =====================================================================
echo.

:: 2. Kiem tra va kich hoat moi truong ao (.venv)
if not exist "%PYTHON_EXE%" (
    echo [*] Moi truong ao .venv chua ton tai. Dang khoi tao...
    python -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [!] Loi: Khong the tao moi truong ao Python. Vui long kiem tra Python 3.10+.
        pause
        exit /b 1
    )
    echo [OK] Da tao moi truong ao .venv thanh cong.
    echo [*] Dang cai dat cac thu vien can thiet tu requirements.txt...
    call "%VENV_DIR%\Scripts\activate.bat"
    python -m pip install --upgrade pip
    pip install -r "%BACKEND_DIR%\requirements.txt"
) else (
    echo [OK] Tim thay moi truong ao .venv. Dang kich hoat...
    call "%VENV_DIR%\Scripts\activate.bat"
)

:: 3. Chuyen vao thu muc backend lam viec
cd /d "%BACKEND_DIR%"

:: 4. Kiem tra du lieu Quy che trong MongoDB
echo [*] Kiem tra du lieu Quy che Hoc vu trong MongoDB...
"%PYTHON_EXE%" -c "from pymongo import MongoClient; client = MongoClient('mongodb://localhost:27017', serverSelectionTimeoutMS=2000); db = client['ntu_edubot_db']; count = db['document_chunks'].count_documents({'metadata.doc_id': 'ntu_quy_che_2026'}); exit(0 if count > 0 else 1)" >nul 2>&1
if errorlevel 1 (
    echo [i] Chua co du lieu Quy che mau trong MongoDB. Tien hanh nap tu dong...
    "%PYTHON_EXE%" "%ROOT_DIR%scripts\db\seed_ntu_data.py"
) else (
    echo [OK] Du lieu Quy che Dai hoc Nguyen Trai da san sang trong MongoDB.
)

:: 5. Kiem tra va tu dong khoi chay Qdrant cuc bo neu VECTOR_BACKEND=qdrant
set "EDUBOT_VECTOR_BACKEND="
set "EDUBOT_QDRANT_URL="
if exist "%BACKEND_DIR%\.env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%BACKEND_DIR%\.env") do (
        set "ENV_KEY=%%A"
        set "ENV_KEY=!ENV_KEY: =!"
        if /i "!ENV_KEY!"=="VECTOR_BACKEND" (
            set "EDUBOT_VECTOR_BACKEND=%%B"
        ) else if /i "!ENV_KEY!"=="QDRANT_URL" (
            set "EDUBOT_QDRANT_URL=%%B"
        )
    )
)
if defined VECTOR_BACKEND set "EDUBOT_VECTOR_BACKEND=%VECTOR_BACKEND%"
if defined QDRANT_URL set "EDUBOT_QDRANT_URL=%QDRANT_URL%"
if defined EDUBOT_VECTOR_BACKEND (
    set "EDUBOT_VECTOR_BACKEND=!EDUBOT_VECTOR_BACKEND:"=!"
    set "EDUBOT_VECTOR_BACKEND=!EDUBOT_VECTOR_BACKEND: =!"
)
if defined EDUBOT_QDRANT_URL (
    set "EDUBOT_QDRANT_URL=!EDUBOT_QDRANT_URL:"=!"
    set "EDUBOT_QDRANT_URL=!EDUBOT_QDRANT_URL: =!"
)

if /i "!EDUBOT_VECTOR_BACKEND!"=="qdrant" (
    set "QDRANT_IS_LOCAL=0"
    if not defined EDUBOT_QDRANT_URL (
        set "QDRANT_IS_LOCAL=1"
    ) else (
        set "QDRANT_URL_CHK=!EDUBOT_QDRANT_URL!/"
        if not "!QDRANT_URL_CHK:://localhost:=!"=="!QDRANT_URL_CHK!" set "QDRANT_IS_LOCAL=1"
        if not "!QDRANT_URL_CHK:://localhost/=!"=="!QDRANT_URL_CHK!" set "QDRANT_IS_LOCAL=1"
        if not "!QDRANT_URL_CHK:://127.0.0.1:=!"=="!QDRANT_URL_CHK!" set "QDRANT_IS_LOCAL=1"
        if not "!QDRANT_URL_CHK:://127.0.0.1/=!"=="!QDRANT_URL_CHK!" set "QDRANT_IS_LOCAL=1"
        if /i "!QDRANT_URL_CHK:~0,10!"=="localhost:" set "QDRANT_IS_LOCAL=1"
        if /i "!QDRANT_URL_CHK:~0,10!"=="localhost/" set "QDRANT_IS_LOCAL=1"
        if "!QDRANT_URL_CHK:~0,10!"=="127.0.0.1:" set "QDRANT_IS_LOCAL=1"
        if "!QDRANT_URL_CHK:~0,10!"=="127.0.0.1/" set "QDRANT_IS_LOCAL=1"
    )
    if "!QDRANT_IS_LOCAL!"=="1" (
        if not defined QDRANT_BIN set "QDRANT_BIN=E:\tools\qdrant\qdrant.exe"
        set "QDRANT_BIN=!QDRANT_BIN:"=!"
        if not defined QDRANT_BIN set "QDRANT_BIN=E:\tools\qdrant\qdrant.exe"
        curl.exe -sf http://localhost:6333/readyz >nul 2>&1
        if not errorlevel 1 (
            echo [OK] Qdrant Server da chay san tai http://localhost:6333.
        ) else if exist "!QDRANT_BIN!" (
            for %%I in ("!QDRANT_BIN!") do set "QDRANT_DIR=%%~dpI"
            if "!QDRANT_DIR:~-1!"=="\" if not "!QDRANT_DIR:~-2!"==":\" set "QDRANT_DIR=!QDRANT_DIR:~0,-1!"
            echo [*] Dang khoi chay Qdrant Server tu "!QDRANT_BIN!"...
            start "Qdrant Server" /D "!QDRANT_DIR!" /MIN "!QDRANT_BIN!"
            set "QDRANT_READY=0"
            for /l %%T in (1,1,15) do (
                if "!QDRANT_READY!"=="0" (
                    timeout /t 1 /nobreak >nul
                    curl.exe -sf http://localhost:6333/readyz >nul 2>&1
                    if not errorlevel 1 set "QDRANT_READY=1"
                )
            )
            if "!QDRANT_READY!"=="1" (
                echo [OK] Qdrant Server da san sang tai http://localhost:6333.
            ) else (
                echo [!] Canh bao: Qdrant Server chua phan hoi sau 15 giay. Tiep tuc chay Uvicorn - fail-open ve MongoDB.
            )
        ) else (
            echo [!] Canh bao: Khong tim thay Qdrant tai "!QDRANT_BIN!". Tiep tuc chay Uvicorn - fail-open ve MongoDB.
        )
    )
)

:: 6. Lay dia chi IPv4 LAN de ket noi dien thoai
set "LAN_IP="
for /f "delims=" %%i in ('"%PYTHON_EXE%" -c "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(('8.8.8.8', 80)); print(s.getsockname()[0]); s.close()" 2^>nul') do (
    set "LAN_IP=%%i"
)

echo.
echo =====================================================================
echo  He thong NTU EduBot dang khoi chay tai:
echo    - Cong Sinh vien [Localhost] : http://localhost:8000/
echo    - Cong Giao vu   [Localhost] : http://localhost:8000/admin
echo    - Swagger UI     [Localhost] : http://localhost:8000/docs
if defined LAN_IP (
    echo    - Cong Sinh vien [LAN]       : http://!LAN_IP!:8000/
    echo    - Cong Giao vu   [LAN]       : http://!LAN_IP!:8000/admin
    echo    - Swagger UI     [LAN]         : http://!LAN_IP!:8000/docs
)
echo.
echo  Tu dong mo Cong Sinh vien sau 3 giay...
echo  Nhan Ctrl + C de dung may chu.
echo =====================================================================
echo.

:: 7. Tu dong mo trinh duyet Cong Sinh vien sau 3 giay
start "" cmd /c "timeout /t 3 /nobreak >nul & start http://localhost:8000/"

:: 8. Khoi chay Uvicorn Server qua Python module voi app-dir chuan xac
"%PYTHON_EXE%" -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000 --app-dir "%BACKEND_DIR%"

pause
