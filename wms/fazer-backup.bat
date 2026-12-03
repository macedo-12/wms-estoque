@echo off
cd /d "%~dp0"
call "%~dp0_python.bat"
if errorlevel 1 (
  echo Python nao encontrado.
  if not "%1"=="auto" pause
  exit /b 1
)
%PYCMD% backup.py
set RC=%errorlevel%
if not "%RC%"=="0" echo ATENCAO: o backup FALHOU. Veja backups\backup.log
if not "%1"=="auto" pause
exit /b %RC%
