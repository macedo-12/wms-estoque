@echo off
cd /d "%~dp0"
echo Configurando o WMS para iniciar quando voce entrar no Windows
echo e fazer backup todo dia as 18:00...
schtasks /create /tn "WMS Estoque" /tr "\"%~dp0iniciar-wms.bat\"" /sc onlogon /f
schtasks /create /tn "WMS Backup" /tr "\"%~dp0fazer-backup.bat\" auto" /sc daily /st 18:00 /f
echo.
echo Se apareceu SUCESSO nas duas linhas acima, esta tudo pronto.
echo Se apareceu ACESSO NEGADO, clique com o botao direito neste arquivo e escolha "Executar como administrador".
pause
