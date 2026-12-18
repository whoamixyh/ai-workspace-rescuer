@echo off
chcp 65001 >nul
title ai-workspace-rescuer
cd /d "%~dp0"
where python >nul 2>nul && (set PY=python) || (set PY=py)
%PY% -c "import zstandard" 2>nul || %PY% -m pip install zstandard -q 2>nul
%PY% server.py 8766
pause
