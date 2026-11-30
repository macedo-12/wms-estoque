@echo off
schtasks /delete /tn "WMS Estoque" /f
schtasks /delete /tn "WMS Backup" /f
pause
