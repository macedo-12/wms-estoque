@echo off
cd /d "%~dp0"
set PYCMD=python
where python >nul 2>nul || set PYCMD=py -3
%PYCMD% backup.py
if not "%1"=="auto" pause
