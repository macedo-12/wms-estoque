#!/usr/bin/env python3
"""WMS Estoque – servidor para rede privada. Só biblioteca padrão do Python 3.9+ (HTTP + SQLite)."""
import os, json, sqlite3, hashlib, hmac, secrets, time, csv, io, re, math, tempfile
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from http.cookies import SimpleCookie
from urllib.parse import urlparse
from pathlib import Path

BASE = Path(__file__).parent
DB = os.environ.get('WMS_DB', str(BASE / 'wms.db'))
HOST = os.environ.get('WMS_HOST', '0.0.0.0'); PORT = int(os.environ.get('WMS_PORT', '8080'))
SESSION_S = 12 * 3600
MATS = ['CLASSIFICADO', 'CLEAN', 'LOTE FINAL', 'DESCARTE']
EMBS = {'CONTAINER', 'BAG', 'PALETE', 'BBM'}
KINDS = {'hibrido', 'contrato', 'peneira', 'motivo'}
TYPES = {}
for m in MATS:
    TYPES['E' + m] = ('e', 1, m, 'Entrada de ' + m.lower()); TYPES['B' + m] = ('b', -1, m, 'Baixa de ' + m.lower())
TYPES['A+'] = ('a', 1, None, 'Ajuste de inventário (+)'); TYPES['A-'] = ('a', -1, None, 'Ajuste de inventário (−)')
FAILS = {}  # ip -> (contagem, inicio)
HTTPS = os.environ.get('WMS_HTTPS') == '1'          # 1 = atras de proxy HTTPS (cookie Secure + HSTS)
TRUST_PROXY = os.environ.get('WMS_TRUST_PROXY') == '1'  # 1 = usar X-Forwarded-For do proxy
SECURE = '; Secure' if HTTPS else ''
LBL = {'hibrido': 'Híbrido', 'contrato': 'Contrato', 'peneira': 'Peneira', 'motivo': 'Motivo'}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN('admin','operador')), salt BLOB NOT NULL, pw BLOB NOT NULL, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, exp REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cad(kind TEXT NOT NULL, item TEXT NOT NULL, PRIMARY KEY(kind,item));
CREATE TABLE IF NOT EXISTS mov(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, tid TEXT NOT NULL, tipo TEXT NOT NULL,
  k TEXT NOT NULL, sign INTEGER NOT NULL, mat TEXT NOT NULL, lote TEXT NOT NULL, hib TEXT NOT NULL, pen TEXT NOT NULL, con TEXT NOT NULL,
  emb TEXT NOT NULL, qtd REAL NOT NULL CHECK(qtd>0), un TEXT NOT NULL, vol INTEGER NOT NULL CHECK(vol>=1), setor TEXT NOT NULL,
  rua TEXT NOT NULL, mot TEXT NOT NULL, user_id INTEGER NOT NULL, user TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS mov_lote ON mov(mat,lote,un);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, user TEXT, action TEXT, detail TEXT);
CREATE TRIGGER IF NOT EXISTS mov_no_upd BEFORE UPDATE ON mov BEGIN SELECT RAISE(ABORT,'movimentos são imutáveis'); END;
CREATE TRIGGER IF NOT EXISTS mov_no_del BEFORE DELETE ON mov BEGIN SELECT RAISE(ABORT,'movimentos são imutáveis'); END;
CREATE TRIGGER IF NOT EXISTS aud_no_upd BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT,'auditoria é imutável'); END;
CREATE TRIGGER IF NOT EXISTS aud_no_del BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT,'auditoria é imutável'); END;
"""

def conn():
    c = sqlite3.connect(DB, timeout=15, isolation_level=None); c.row_factory = sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA foreign_keys=ON'); return c

def hpw(pw, salt): return hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
def audit(c, user, action, detail=''): c.execute('INSERT INTO audit(ts,user,action,detail) VALUES(?,?,?,?)', (int(time.time() * 1000), user, action, detail))
def add_user(c, username, name, role, pw):
    salt = secrets.token_bytes(16); c.execute('INSERT INTO users(username,name,role,salt,pw) VALUES(?,?,?,?,?)', (username, name, role, salt, hpw(pw, salt)))

def init():
    c = conn(); c.executescript(SCHEMA)
    if not c.execute('SELECT 1 FROM users').fetchone():
        pw = os.environ.get('WMS_ADMIN_PASSWORD') or secrets.token_urlsafe(9)
        add_user(c, 'admin', 'Administrador', 'admin', pw); audit(c, 'sistema', 'admin_criado')
        print(f'\n*** Usuário inicial: admin   Senha: {pw}\n*** Anote e troque a senha no primeiro acesso (aba Usuários > Nova senha).\n')
    c.close()

def clean(v, n=60):
    return re.sub(r'\s+', ' ', str(v if v is not None else '')).strip()[:n]

class Err(Exception):
    def __init__(s, code, msg): s.code, s.msg = code, msg

class H(BaseHTTPRequestHandler):
    server_version = 'WMS'
    def log_message(self, *a): pass
    def out(self, code, body, ctype='application/json', extra=None):
        if not isinstance(body, bytes): body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code); self.send_header('Content-Type', ctype + ('; charset=utf-8' if ctype.startswith('text') or 'json' in ctype else ''))
        self.send_header('Content-Length', str(len(body))); self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff'); self.send_header('X-Frame-Options', 'DENY'); self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
        if HTTPS: self.send_header('Strict-Transport-Security', 'max-age=31536000')
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)
    def ip(self):
        if TRUST_PROXY:
            x = self.headers.get('X-Forwarded-For', '').split(',')[0].strip()
            if x: return x[:64]
        return self.client_address[0]
    def user(self, c):
        ck = SimpleCookie(self.headers.get('Cookie', '')); t = ck.get('wms')
        if not t: return None
        return c.execute('SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.exp>? AND u.active=1', (t.value, time.time())).fetchone()
    def need(self, c, admin=False):
        u = self.user(c)
        if not u: raise Err(401, 'Sessão expirada. Entre novamente.')
        if admin and u['role'] != 'admin': raise Err(403, 'Apenas administradores podem fazer isso.')
        return u
    def body(self):
        if 'application/json' not in self.headers.get('Content-Type', ''): raise Err(415, 'Requisição inválida.')
        o = self.headers.get('Origin')
        if o and urlparse(o).netloc != self.headers.get('Host'): raise Err(403, 'Origem não permitida.')
        n = int(self.headers.get('Content-Length') or 0)
        if n > 20000: raise Err(413, 'Requisição grande demais.')
        try: d = json.loads(self.rfile.read(n) or b'{}')
        except ValueError: raise Err(400, 'JSON inválido.')
        if not isinstance(d, dict): raise Err(400, 'JSON inválido.')
        return d
    def handle_one(self, post):
        path = urlparse(self.path).path; c = conn()
        try:
            if not post:
                if path in ('/', '/index.html'): return self.out(200, (BASE / 'static/index.html').read_bytes(), 'text/html')
                if path == '/logo.jpg': return self.out(200, (BASE / 'static/logo.jpg').read_bytes(), 'image/jpeg')
                if path == '/api/me':
                    u = self.need(c); return self.out(200, {'user': {'name': u['name'], 'role': u['role']}})
                if path == '/api/state': return self.state(c)
                if path == '/api/users':
                    self.need(c, True); return self.out(200, {'users': [dict(r) for r in c.execute('SELECT id,username,name,role,active FROM users ORDER BY username')]})
                if path == '/api/export.csv': return self.export(c)
                if path == '/api/backup': return self.backup(c)
                raise Err(404, 'Não encontrado.')
            d = self.body()
            if path == '/api/login': return self.login(c, d)
            if path == '/api/logout':
                ck = SimpleCookie(self.headers.get('Cookie', '')).get('wms')
                if ck: c.execute('DELETE FROM sessions WHERE token=?', (ck.value,))
                return self.out(200, {'ok': 1}, extra={'Set-Cookie': 'wms=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict' + SECURE})
            if path == '/api/mov': return self.mov(c, d)
            if path in ('/api/cad', '/api/cad/del'):
                u = self.need(c, True); k, it = d.get('kind'), clean(d.get('item')).upper()
                if k not in KINDS or not it: raise Err(400, 'Item inválido.')
                if path == '/api/cad': c.execute('INSERT OR IGNORE INTO cad VALUES(?,?)', (k, it)); audit(c, u['username'], 'cad_add', f'{k}:{it}')
                else: c.execute('DELETE FROM cad WHERE kind=? AND item=?', (k, it)); audit(c, u['username'], 'cad_del', f'{k}:{it}')
                return self.out(200, {'ok': 1})
            if path == '/api/users':
                u = self.need(c, True); un = clean(d.get('username'), 30).lower(); pw = str(d.get('password') or '')
                if not re.fullmatch(r'[a-z0-9._-]{3,30}', un) or not clean(d.get('name')) or d.get('role') not in ('admin', 'operador'): raise Err(400, 'Informe usuário (3 a 30 letras/números), nome e perfil.')
                if len(pw) < 8: raise Err(400, 'A senha precisa ter ao menos 8 caracteres.')
                try: add_user(c, un, clean(d['name']), d['role'], pw)
                except sqlite3.IntegrityError: raise Err(409, 'Esse usuário já existe.')
                audit(c, u['username'], 'user_add', f"{un}:{d['role']}"); return self.out(200, {'ok': 1})
            if path == '/api/users/update':
                u = self.need(c, True); uid = int(d.get('id') or 0)
                t = c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
                if not t: raise Err(404, 'Usuário não encontrado.')
                if 'password' in d:
                    pw = str(d['password'])
                    if len(pw) < 8: raise Err(400, 'A senha precisa ter ao menos 8 caracteres.')
                    s = secrets.token_bytes(16); c.execute('UPDATE users SET salt=?,pw=? WHERE id=?', (s, hpw(pw, s), uid)); c.execute('DELETE FROM sessions WHERE user_id=?', (uid,)); audit(c, u['username'], 'user_pw', t['username'])
                if 'active' in d:
                    if uid == u['id']: raise Err(400, 'Você não pode desativar o próprio usuário.')
                    c.execute('UPDATE users SET active=? WHERE id=?', (1 if d['active'] else 0, uid)); c.execute('DELETE FROM sessions WHERE user_id=?', (uid,)); audit(c, u['username'], 'user_active', f"{t['username']}:{d['active']}")
                return self.out(200, {'ok': 1})
            raise Err(404, 'Não encontrado.')
        except Err as e: self.out(e.code, {'error': e.msg})
        except Exception as e:
            print('erro:', repr(e)); self.out(500, {'error': 'Erro interno do servidor.'})
        finally: c.close()
    def do_GET(self): self.handle_one(False)
    def do_POST(self): self.handle_one(True)

    def login(self, c, d):
        ip = self.ip(); n, t0 = FAILS.get(ip, (0, 0))
        if n >= 5 and time.time() - t0 < 300: raise Err(429, 'Muitas tentativas. Aguarde 5 minutos.')
        un = clean(d.get('username'), 30).lower(); u = c.execute('SELECT * FROM users WHERE username=? AND active=1', (un,)).fetchone()
        ok = u and hmac.compare_digest(hpw(str(d.get('password') or ''), u['salt']), u['pw'])
        if not ok:
            FAILS[ip] = (n + 1, t0 if n and time.time() - t0 < 300 else time.time()); audit(c, un, 'login_falhou', ip)
            raise Err(401, 'Usuário ou senha incorretos.')
        FAILS.pop(ip, None); c.execute('DELETE FROM sessions WHERE exp<?', (time.time(),)); tok = secrets.token_urlsafe(32)
        c.execute('INSERT INTO sessions VALUES(?,?,?)', (tok, u['id'], time.time() + SESSION_S)); audit(c, un, 'login', ip)
        self.out(200, {'user': {'name': u['name'], 'role': u['role']}}, extra={'Set-Cookie': f'wms={tok}; Path=/; Max-Age={SESSION_S}; HttpOnly; SameSite=Strict' + SECURE})

    def state(self, c):
        self.need(c)
        cad = {k: [r['item'] for r in c.execute('SELECT item FROM cad WHERE kind=? ORDER BY item', (k,))] for k in KINDS}
        movs = [dict(r) for r in c.execute('SELECT * FROM mov ORDER BY id DESC LIMIT 500')]
        sal = [dict(r) for r in c.execute("""SELECT m.mat,m.lote,m.un,ROUND(SUM(m.sign*m.qtd),2) sal,SUM(m.sign*m.vol) vol,l.hib,l.pen,l.con,l.emb,l.setor,l.rua
          FROM mov m JOIN (SELECT mat,lote,un,MAX(id) mid FROM mov GROUP BY mat,lote,un) x ON x.mat=m.mat AND x.lote=m.lote AND x.un=m.un
          JOIN mov l ON l.id=x.mid GROUP BY m.mat,m.lote,m.un HAVING sal>0.005""")]
        for r in sal: r['qtd'] = r.pop('sal')
        self.out(200, {'cad': cad, 'movs': movs, 'saldos': sal})

    def mov(self, c, d):
        u = self.need(c); t = TYPES.get(d.get('tid'))
        if not t: raise Err(400, 'Tipo de movimento inválido.')
        k, sign, mat, tipo = t; mat = mat or d.get('mat')
        if mat not in MATS: raise Err(400, 'Escolha o material do ajuste.')
        lote, setor, rua = clean(d.get('lote')).upper(), clean(d.get('setor')).upper(), clean(d.get('rua')).upper()
        if not (lote and setor and rua): raise Err(400, 'Preencha lote, setor e rua.')
        if d.get('emb') not in EMBS or d.get('un') not in ('KG', 'SC'): raise Err(400, 'Embalagem ou unidade inválida.')
        try: q = round(float(d.get('qtd')), 2); vol = int(d.get('vol'))
        except (TypeError, ValueError): raise Err(400, 'Quantidade e volumes devem ser números.')
        if not (math.isfinite(q) and 0 < q <= 1e9) or vol < 1 or vol > 10**7: raise Err(400, 'Quantidade e volumes devem ser maiores que zero.')
        f = {}
        for key, kind in (('hib', 'hibrido'), ('pen', 'peneira'), ('con', 'contrato'), ('mot', 'motivo')):
            f[key] = clean(d.get(key)).upper()
            if not c.execute('SELECT 1 FROM cad WHERE kind=? AND item=?', (kind, f[key])).fetchone(): raise Err(400, f"{LBL[kind]} não cadastrado.")
        c.execute('BEGIN IMMEDIATE')
        try:
            if sign < 0:
                av = c.execute('SELECT COALESCE(SUM(sign*qtd),0) FROM mov WHERE mat=? AND lote=? AND un=?', (mat, lote, d['un'])).fetchone()[0]
                if q > av + 1e-9: raise Err(409, f'Saldo insuficiente: {av:g} {d["un"]} disponíveis no lote {lote} ({mat.lower()}).')
            c.execute('INSERT INTO mov(ts,tid,tipo,k,sign,mat,lote,hib,pen,con,emb,qtd,un,vol,setor,rua,mot,user_id,user) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (int(time.time() * 1000), d['tid'], tipo, k, sign, mat, lote, f['hib'], f['pen'], f['con'], d['emb'], q, d['un'], vol, setor, rua, f['mot'], u['id'], u['name']))
            audit(c, u['username'], 'mov', f'{tipo} {lote} {q} {d["un"]}'); c.execute('COMMIT')
        except BaseException: c.execute('ROLLBACK'); raise
        self.out(200, {'ok': 1, 'lote': lote})

    def export(self, c):
        u = self.need(c, True); s = io.StringIO(); w = csv.writer(s, delimiter=';')
        cols = ['id', 'ts', 'tipo', 'mat', 'lote', 'hib', 'pen', 'con', 'emb', 'qtd', 'un', 'vol', 'setor', 'rua', 'mot', 'user']
        w.writerow(['ID', 'Data/hora', 'Movimento', 'Material', 'Lote', 'Híbrido', 'Peneira', 'Contrato', 'Embalagem', 'Quantidade (com sinal)', 'Un.', 'Volumes', 'Setor', 'Rua', 'Motivo', 'Responsável'])
        for r in c.execute('SELECT *,sign*qtd AS sq FROM mov ORDER BY id'):
            row = [r['id'], time.strftime('%d/%m/%Y %H:%M:%S', time.localtime(r['ts'] / 1000))]
            row += [("'" + str(r[x]) if str(r[x])[:1] in '=+-@' else r[x]) for x in cols[2:9]]
            row += [str(r['sq']).replace('.', ','), r['un'], r['vol'], r['setor'], r['rua'], r['mot'], r['user']]; w.writerow(row)
        audit(c, u['username'], 'export_csv')
        self.out(200, b'\xef\xbb\xbf' + s.getvalue().encode(), 'text/csv', {'Content-Disposition': 'attachment; filename="movimentos.csv"'})

    def backup(self, c):
        u = self.need(c, True); fd, p = tempfile.mkstemp(suffix='.db'); os.close(fd)
        try:
            b = sqlite3.connect(p); c.backup(b); b.close(); data = Path(p).read_bytes()
        finally: os.unlink(p)
        audit(c, u['username'], 'backup')
        self.out(200, data, 'application/octet-stream', {'Content-Disposition': f'attachment; filename="wms-backup-{time.strftime("%Y%m%d-%H%M")}.db"'})

if __name__ == '__main__':
    init(); print(f'WMS rodando em http://{HOST}:{PORT}  (banco: {DB})')
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
