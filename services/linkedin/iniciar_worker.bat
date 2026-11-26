@echo off
cd /d "%~dp0"
echo ============================================================
echo   LinkedIn Profile Pipeline - Worker 24/7 (Free Tier Guard)
echo   Pressione Ctrl+C para parar com seguranca.
echo ============================================================
python run.py init
python run.py worker
pause
