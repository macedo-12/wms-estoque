@echo off
net session >nul 2>&1
if errorlevel 1 (
  echo Execute como administrador ^(botao direito ^> "Executar como administrador"^).
  pause
  exit /b 1
)
echo Parando o servidor em segundo plano e removendo o inicio automatico...
schtasks /end /tn "WMS Estoque" >nul 2>&1
schtasks /delete /tn "WMS Estoque" /f
schtasks /delete /tn "WMS Backup" /f
netsh advfirewall firewall delete rule name="WMS Estoque"
echo.
echo Pronto. Para usar de novo sem inicio automatico, abra iniciar-wms.bat.
pause
