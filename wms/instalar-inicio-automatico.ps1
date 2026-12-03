# Chamado por instalar-inicio-automatico.bat (como administrador).
# - "WMS Estoque": sobe o servidor quando o Windows LIGA (sem precisar de login), como SYSTEM,
#   em segundo plano, reiniciando sozinho se cair. Saida em logs\wms.log.
# - "WMS Backup": backup verificado todo dia as 18:00; se o PC estiver desligado nesse horario,
#   roda assim que ligar.
# - Libera a porta 8080 no firewall (apenas redes Privada/Dominio).
$ErrorActionPreference = 'Stop'
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$port = 8080

try {
    $py = (Get-Content -LiteralPath (Join-Path $dir 'python-path.txt') -TotalCount 1).Trim()
    if (-not $py -or -not (Test-Path -LiteralPath $py)) { throw "Python nao encontrado ($py)." }

    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest

    $log = Join-Path $dir 'logs\wms.log'
    $act = New-ScheduledTaskAction -Execute $py -Argument "-u server.py --log `"$log`"" -WorkingDirectory $dir
    $trg = New-ScheduledTaskTrigger -AtStartup
    $set = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName 'WMS Estoque' -Action $act -Trigger $trg -Principal $principal -Settings $set -Force | Out-Null
    Write-Host 'OK  tarefa "WMS Estoque" (inicia com o Windows, sem login)'

    $bact = New-ScheduledTaskAction -Execute $py -Argument 'backup.py' -WorkingDirectory $dir
    $btrg = New-ScheduledTaskTrigger -Daily -At '18:00'
    $bset = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Hours 1)
    Register-ScheduledTask -TaskName 'WMS Backup' -Action $bact -Trigger $btrg -Principal $principal -Settings $bset -Force | Out-Null
    Write-Host 'OK  tarefa "WMS Backup" (todo dia 18:00, ou ao ligar se o PC estava desligado)'

    Get-NetFirewallRule -DisplayName 'WMS Estoque' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName 'WMS Estoque' -Direction Inbound -Protocol TCP -LocalPort $port `
        -Action Allow -Profile Domain, Private | Out-Null
    Write-Host "OK  porta $port liberada no firewall (redes Privada/Dominio)"

    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        Write-Host ''
        Write-Host "ATENCAO: ja existe um WMS rodando na porta $port (provavelmente uma janela do iniciar-wms.bat)."
        Write-Host 'Feche essa(s) janela(s) e reinicie o computador (ou rode: schtasks /run /tn "WMS Estoque").'
    } else {
        Start-ScheduledTask -TaskName 'WMS Estoque'
        Write-Host 'OK  servidor iniciado em segundo plano.'
    }

    if (-not (Test-Path -LiteralPath (Join-Path $dir 'backup-destino.txt'))) {
        Write-Host ''
        Write-Host 'RECOMENDADO: crie o arquivo backup-destino.txt com uma pasta em OUTRO disco'
        Write-Host '(HD externo, pendrive ou pasta do OneDrive) para guardar uma copia dos backups.'
    }
    Write-Host ''
    Write-Host 'Pronto. Para desfazer: remover-inicio-automatico.bat (como administrador).'
} catch {
    Write-Host ''
    Write-Host "ERRO: $($_.Exception.Message)"
    exit 1
}
