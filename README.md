# WMS Estoque

Sistema web simples de **controle de estoque (WMS)** para rodar em rede local. Um computador funciona como servidor e os demais acessam pelo navegador.

Feito em **Python puro** (sem dependências externas) com banco **SQLite** e interface em HTML/CSS/JS.

## Funcionalidades

- Cadastro de híbridos, contratos, peneiras e motivos de movimentação
- Registro de entradas, saídas e ajustes de inventário
- Consulta de estoque e histórico de movimentos
- Perfis de **Administrador** e **Operador**
- Exportação em CSV e download de backup do banco
- Movimentos e auditoria imutáveis (correções via ajuste de inventário)

## Requisitos

- Python 3.9 ou superior no computador servidor

## Como iniciar

| Sistema | Comando |
|---|---|
| Windows | Dê dois cliques em `wms/iniciar-wms.bat` |
| Linux / Mac | `cd wms && python3 server.py` |

Na primeira execução é criado o usuário `admin` com uma senha gerada, exibida na janela e salva em `senha-inicial-admin.txt` (o arquivo é apagado quando a senha é trocada no primeiro acesso). Para definir a senha inicial antes, use a variável `WMS_ADMIN_PASSWORD`.

Nos outros computadores, abra `http://IP-DO-SERVIDOR:8080` no navegador.

### Variáveis de ambiente

| Variável | Uso |
|---|---|
| `WMS_PORT` | Porta do servidor (padrão 8080) |
| `WMS_HOST` | Endereço de escuta |
| `WMS_ADMIN_PASSWORD` | Senha inicial do admin |

### Início automático (Windows)

`instalar-inicio-automatico.bat` faz o WMS iniciar com o Windows e libera a porta 8080 no firewall (redes Privada/Domínio). Para desfazer, use `remover-inicio-automatico.bat`.

## Backup

- `fazer-backup.bat` (ou `python backup.py`) cria uma cópia verificada em `backups/`, mantendo as 30 mais recentes.
- Crie `backup-destino.txt` com uma pasta em **outro disco** (HD externo, OneDrive etc.) para que cada backup também seja copiado para lá.
- Não copie o `wms.db` manualmente com o servidor ligado: parte dos dados fica em `wms.db-wal`.

## Segurança

- Senhas com hash scrypt e sessões de 12 horas
- Registro de logins e ações
- Bloqueio temporário após várias tentativas de senha erradas

## Deploy em nuvem (Azure)

A pasta `wms/azure/` traz um script de instalação para Linux e um exemplo de Caddyfile para HTTPS. Veja `wms/azure/LEIA-ME-AZURE.txt`.

## Estrutura

```
wms/
├── server.py          # servidor HTTP + API + SQLite
├── backup.py          # rotina de backup
├── static/            # interface web (HTML, CSS, JS)
├── azure/             # instalação em servidor Linux/Azure
└── *.bat / *.ps1      # atalhos para Windows
```

Instruções completas em [`wms/LEIA-ME.txt`](wms/LEIA-ME.txt).
