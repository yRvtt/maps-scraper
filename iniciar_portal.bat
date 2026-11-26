@echo off
cd /d "%~dp0"
echo ============================================================
echo   Leads Hub - Portal (http://127.0.0.1:8090)
echo   Pressione Ctrl+C para encerrar o servidor.
echo ============================================================
python -m app.main
pause
