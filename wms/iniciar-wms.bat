@echo off
title WMS Estoque - NAO FECHE ESTA JANELA
cd /d "%~dp0"
set PYCMD=
where python >nul 2>nul && set PYCMD=python
if not defined PYCMD where py >nul 2>nul && set PYCMD=py -3
if not defined PYCMD (
  echo Python nao encontrado. Instale em python.org marcando "Add python.exe to PATH".
  pause
  exit /b 1
)
echo ==================================================
echo  WMS Estoque - servidor ligado
echo  Nos outros computadores, abra no navegador:
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /c:"IPv4"') do for /f "tokens=* delims= " %%b in ("%%a") do echo      http://%%b:8080
echo  NAO FECHE ESTA JANELA enquanto o sistema estiver em uso.
echo ==================================================
:loop
%PYCMD% server.py
echo.
echo O servidor parou. Reiniciando em 5 segundos... (feche a janela para encerrar)
timeout /t 5 /nobreak >nul
goto loop
