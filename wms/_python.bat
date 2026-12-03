@echo off
rem Usado pelos outros .bat: define PYCMD com o comando do Python 3.
rem Ordem: python-path.txt (gravado pelo instalador) ^> python ^> py -3.
rem O teste com --version ignora o atalho falso da Microsoft Store.
set "PYEXE="
set "PYCMD="
if exist "%~dp0python-path.txt" set /p PYEXE=<"%~dp0python-path.txt"
if defined PYEXE if exist "%PYEXE%" set PYCMD="%PYEXE%"
if not defined PYCMD (python --version >nul 2>nul && set "PYCMD=python")
if not defined PYCMD (py -3 --version >nul 2>nul && set "PYCMD=py -3")
if not defined PYCMD exit /b 1
exit /b 0
