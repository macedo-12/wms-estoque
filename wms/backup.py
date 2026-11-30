import sqlite3, time, os
from pathlib import Path
base = Path(__file__).parent
db = os.environ.get('WMS_DB', str(base / 'wms.db'))
dest = Path(os.environ.get('WMS_BACKUP_DIR', str(base / 'backups'))); dest.mkdir(exist_ok=True)
out = dest / f"wms-{time.strftime('%Y%m%d-%H%M')}.db"
s = sqlite3.connect(db); t = sqlite3.connect(out); s.backup(t); t.close(); s.close()
for f in sorted(dest.glob('wms-*.db'))[:-30]: f.unlink()   # mantem os 30 mais recentes
print('Backup criado:', out)
