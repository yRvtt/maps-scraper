@echo off
cd /d "%~dp0"
echo ============================================================
echo   LinkedIn Profile CRM - Painel Web (http://127.0.0.1:8091)
echo   Pressione Ctrl+C para encerrar o servidor.
echo ============================================================
python run.py web
pause
