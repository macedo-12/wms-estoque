"""Backup verificado do banco do WMS (pode rodar com o servidor ligado).

- Usa a API de backup do SQLite (inclui o que ainda está no arquivo -wal).
- Verifica a integridade da cópia antes de guardá-la.
- Mantém os 30 mais recentes em WMS_BACKUP_DIR (padrão: pasta backups).
- Copia também para um SEGUNDO destino, fora deste disco, se configurado em
  WMS_BACKUP_COPY ou na 1ª linha do arquivo backup-destino.txt (ao lado deste script).
  Ex.: D:\\Backups-WMS  ou  E:\\WMS (HD externo)  ou a pasta do OneDrive.
- Registra o resultado em backups/backup.log e sai com código 1 em caso de falha.
"""
import os, shutil, sqlite3, sys, time
from pathlib import Path

KEEP = 30
base = Path(__file__).resolve().parent
db = Path(os.environ.get('WMS_DB', str(base / 'wms.db')))
dest = Path(os.environ.get('WMS_BACKUP_DIR', str(base / 'backups')))


def log(msg, err=False):
    line = f'[{time.strftime("%Y-%m-%d %H:%M:%S")}] {msg}'
    print(line, file=sys.stderr if err else sys.stdout)
    try:
        dest.mkdir(parents=True, exist_ok=True)
        with open(dest / 'backup.log', 'a', encoding='utf-8') as fh:
            fh.write(line + '\n')
    except OSError:
        pass


def second_destination():
    p = os.environ.get('WMS_BACKUP_COPY', '').strip()
    cfg = base / 'backup-destino.txt'
    if not p and cfg.is_file():
        for line in cfg.read_text(encoding='utf-8-sig').splitlines():
            line = line.strip().strip('"')
            if line and not line.startswith('#'):
                p = line
                break
    return Path(p) if p else None


def prune(folder):
    for f in sorted(folder.glob('wms-*.db'))[:-KEEP]:  # mantém os 30 mais recentes
        f.unlink()


def main():
    if not db.is_file():
        log(f'ERRO: banco não encontrado em: {db}', err=True)
        return 1

    dest.mkdir(parents=True, exist_ok=True)
    ts = time.strftime('%Y%m%d-%H%M%S')
    out = dest / f'wms-{ts}.db'
    tmp = dest / f'.wms-{ts}.tmp'
    try:
        s = sqlite3.connect(str(db), timeout=60)
        t = sqlite3.connect(str(tmp), timeout=60)
        try:
            s.backup(t)
            chk = t.execute('PRAGMA integrity_check').fetchone()
            if not chk or chk[0] != 'ok':
                raise RuntimeError(f'falhou na verificação de integridade: {chk}')
        finally:
            t.close()
            s.close()
        tmp.replace(out)
    except Exception as e:
        if tmp.exists():
            tmp.unlink()
        log(f'ERRO ao criar backup: {e}', err=True)
        return 1
    prune(dest)
    log(f'OK  backup criado e verificado: {out}')

    second = second_destination()
    if second is None:
        log('AVISO: sem 2º destino (backup-destino.txt). Os backups estão só neste disco; '
            'se ele falhar, perde-se tudo.')
        return 0
    try:
        second.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out, second / out.name)
        prune(second)
        log(f'OK  cópia externa: {second / out.name}')
        return 0
    except OSError as e:
        log(f'ERRO ao copiar para o 2º destino {second}: {e}', err=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
