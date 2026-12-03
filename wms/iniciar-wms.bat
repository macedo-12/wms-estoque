@echo off
title WMS Estoque - NAO FECHE ESTA JANELA
cd /d "%~dp0"
call "%~dp0_python.bat"
if errorlevel 1 (
  echo Python nao encontrado. Instale Python 3.9+ em python.org e execute novamente.
  pause
  exit /b 1
)
echo ==================================================
echo  WMS Estoque
echo  Nos outros computadores, abra no navegador:
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /c:"IPv4"') do for /f "tokens=* delims= " %%b in ("%%a") do echo      http://%%b:8080
echo  NAO FECHE ESTA JANELA enquanto o sistema estiver em uso.
echo ==================================================
:loop
%PYCMD% -u server.py
set RC=%errorlevel%
if "%RC%"=="3" goto emuso
echo.
echo O servidor parou. Reiniciando em 5 segundos... (feche a janela para encerrar)
timeout /t 5 /nobreak >nul
goto loop

:emuso
echo.
echo O WMS JA ESTA RODANDO neste computador (outra janela ou o inicio automatico).
echo Nao e preciso abrir de novo: use os enderecos acima no navegador.
pause
exit /b 3
