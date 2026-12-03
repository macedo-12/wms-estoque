@echo off
cd /d "%~dp0"
net session >nul 2>&1
if errorlevel 1 (
  echo Este instalador precisa de permissao de administrador.
  echo Clique com o botao direito neste arquivo e escolha "Executar como administrador".
  pause
  exit /b 1
)
del "%~dp0python-path.txt" >nul 2>&1
call "%~dp0_python.bat"
if errorlevel 1 (
  echo Python nao encontrado. Instale Python 3.9+ em python.org e execute novamente.
  pause
  exit /b 1
)
rem Grava o caminho completo do Python: a tarefa roda como SYSTEM, que nao enxerga o PATH do usuario.
%PYCMD% -c "import sys; print(sys.executable)" > "%~dp0python-path.txt"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar-inicio-automatico.ps1"
pause
