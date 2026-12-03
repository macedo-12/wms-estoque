#!/usr/bin/env python3
"""WMS Estoque – servidor para rede privada. Só biblioteca padrão do Python 3.9+ (HTTP + SQLite)."""
import os, sys, json, sqlite3, hashlib, hmac, secrets, time, csv, re, math, tempfile, threading, traceback
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from http.cookies import SimpleCookie
from urllib.parse import urlparse, parse_qs
from pathlib import Path

BASE = Path(__file__).parent
DB = os.environ.get('WMS_DB', str(BASE / 'wms.db'))
HOST = os.environ.get('WMS_HOST', '0.0.0.0')
PORT = int(os.environ.get('WMS_PORT', '8080'))
SESSION_S = 12 * 3600
MAX_BODY = 20000
MAX_WORKERS = int(os.environ.get('WMS_MAX_WORKERS', '64'))
SOCKET_TIMEOUT = 15
ACCESS_LOG = os.environ.get('WMS_ACCESS_LOG') == '1'

MATS = ['CLASSIFICADO', 'CLEAN', 'LOTE FINAL', 'DESCARTE']
EMBS = {'CONTAINER', 'BAG', 'PALETE', 'BBM'}
KINDS = {'hibrido', 'contrato', 'peneira', 'motivo'}
TYPES = {}
for m in MATS:
    TYPES['E' + m] = ('e', 1, m, 'Entrada de ' + m.lower())
    TYPES['B' + m] = ('b', -1, m, 'Baixa de ' + m.lower())
TYPES['A+'] = ('a', 1, None, 'Ajuste de inventário (+)')
TYPES['A-'] = ('a', -1, None, 'Ajuste de inventário (−)')

HTTPS = os.environ.get('WMS_HTTPS') == '1'          # 1 = atrás de proxy HTTPS (cookie Secure + HSTS)
TRUST_PROXY = os.environ.get('WMS_TRUST_PROXY') == '1'  # 1 = usar X-Forwarded-For do proxy confiável
SECURE = '; Secure' if HTTPS else ''
LBL = {'hibrido': 'Híbrido', 'contrato': 'Contrato', 'peneira': 'Peneira', 'motivo': 'Motivo'}

FAIL_LOCK = threading.Lock()
FAILS_PAIR = {}   # (ip, username) -> (count, window_start)
FAILS_IP = {}     # ip -> (count, window_start)
FAILS_USER = {}   # username -> (count, window_start)
FAIL_WINDOW = 300
TRUST_WINDOW = 30 * 86400   # IP que já entrou com sucesso neste usuário nos últimos 30 dias não sofre o bloqueio por usuário/IP
INIT_PW_FILE = Path(DB).resolve().parent / 'senha-inicial-admin.txt'
DUMMY_SALT = b'\x00' * 16
DUMMY_HASH = hashlib.scrypt(b'dummy-password-for-timing', salt=DUMMY_SALT, n=2**14, r=8, p=1, dklen=32)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN('admin','operador')),
  salt BLOB NOT NULL,
  pw BLOB NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  must_change_pw INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  exp REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS sessions_exp ON sessions(exp);

CREATE TABLE IF NOT EXISTS cad(
  kind TEXT NOT NULL,
  item TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY(kind, item)
);

CREATE TABLE IF NOT EXISTS mov(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER NOT NULL,
  tid TEXT NOT NULL,
  tipo TEXT NOT NULL,
  k TEXT NOT NULL,
  sign INTEGER NOT NULL,
  mat TEXT NOT NULL,
  lote TEXT NOT NULL,
  hib TEXT NOT NULL,
  pen TEXT NOT NULL,
  con TEXT NOT NULL,
  emb TEXT NOT NULL,
  qtd REAL NOT NULL CHECK(qtd>0),
  un TEXT NOT NULL,
  vol INTEGER NOT NULL CHECK(vol>=1),
  setor TEXT NOT NULL,
  rua TEXT NOT NULL,
  mot TEXT NOT NULL,
  user_id INTEGER NOT NULL REFERENCES users(id),
  user TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mov_lote ON mov(mat, lote, un);
CREATE INDEX IF NOT EXISTS mov_pos ON mov(mat, lote, un, setor, rua, emb);
CREATE INDEX IF NOT EXISTS mov_ts ON mov(ts DESC);

CREATE TABLE IF NOT EXISTS stock(
  mat TEXT NOT NULL,
  lote TEXT NOT NULL,
  un TEXT NOT NULL,
  setor TEXT NOT NULL,
  rua TEXT NOT NULL,
  emb TEXT NOT NULL,
  qtd_cents INTEGER NOT NULL CHECK(qtd_cents>=0),
  vol INTEGER NOT NULL CHECK(vol>=0),
  hib TEXT NOT NULL,
  pen TEXT NOT NULL,
  con TEXT NOT NULL,
  PRIMARY KEY(mat, lote, un, setor, rua, emb)
);

CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER,
  user TEXT,
  action TEXT,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts DESC);
CREATE INDEX IF NOT EXISTS audit_user ON audit(user, action, ts);

CREATE TRIGGER IF NOT EXISTS mov_no_upd BEFORE UPDATE ON mov BEGIN SELECT RAISE(ABORT,'movimentos são imutáveis'); END;
CREATE TRIGGER IF NOT EXISTS mov_no_del BEFORE DELETE ON mov BEGIN SELECT RAISE(ABORT,'movimentos são imutáveis'); END;
CREATE TRIGGER IF NOT EXISTS aud_no_upd BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT,'auditoria é imutável'); END;
CREATE TRIGGER IF NOT EXISTS aud_no_del BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT,'auditoria é imutável'); END;
"""

def conn():
    c = sqlite3.connect(DB, timeout=15, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA foreign_keys=ON')
    return c

def hpw(pw, salt):
    return hashlib.scrypt(pw.encode('utf-8'), salt=salt, n=2**14, r=8, p=1, dklen=32)

def audit(c, user, action, detail=''):
    c.execute('INSERT INTO audit(ts,user,action,detail) VALUES(?,?,?,?)',
              (int(time.time() * 1000), user, action, detail))

def add_user(c, username, name, role, pw, must_change_pw=0):
    salt = secrets.token_bytes(16)
    c.execute(
        'INSERT INTO users(username,name,role,salt,pw,must_change_pw) VALUES(?,?,?,?,?,?)',
        (username, name, role, salt, hpw(pw, salt), 1 if must_change_pw else 0)
    )

def check_pw_policy(pw):
    if not isinstance(pw, str) or len(pw) < 8 or len(pw) > 128:
        raise Err(400, 'A senha precisa ter entre 8 e 128 caracteres.')

def rebuild_stock(c):
    c.execute('DELETE FROM stock')
    rows = c.execute("""
        SELECT m.mat, m.lote, m.un, m.setor, m.rua, m.emb,
               SUM(m.sign * CAST(ROUND(m.qtd * 100) AS INTEGER)) AS qc,
               SUM(m.sign * m.vol) AS v,
               l.hib, l.pen, l.con
        FROM mov m
        JOIN (
            SELECT mat, lote, un, setor, rua, emb, MAX(id) AS mid
            FROM mov
            GROUP BY mat, lote, un, setor, rua, emb
        ) x ON x.mat=m.mat AND x.lote=m.lote AND x.un=m.un AND x.setor=m.setor AND x.rua=m.rua AND x.emb=m.emb
        JOIN mov l ON l.id=x.mid
        GROUP BY m.mat, m.lote, m.un, m.setor, m.rua, m.emb
        HAVING qc > 0
    """).fetchall()
    for r in rows:
        c.execute(
            'INSERT INTO stock(mat,lote,un,setor,rua,emb,qtd_cents,vol,hib,pen,con) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (r['mat'], r['lote'], r['un'], r['setor'], r['rua'], r['emb'],
             int(r['qc']), max(0, int(r['v'])), r['hib'], r['pen'], r['con'])
        )

def migrate(c):
    ucols = {r['name'] for r in c.execute('PRAGMA table_info(users)')}
    if 'must_change_pw' not in ucols:
        c.execute('ALTER TABLE users ADD COLUMN must_change_pw INTEGER NOT NULL DEFAULT 0')
    ccols = {r['name'] for r in c.execute('PRAGMA table_info(cad)')}
    if 'active' not in ccols:
        c.execute('ALTER TABLE cad ADD COLUMN active INTEGER NOT NULL DEFAULT 1')
    # Sincroniza tabela materializada de saldos se houver movimentos sem saldo sincronizado
    has_mov = c.execute('SELECT 1 FROM mov LIMIT 1').fetchone()
    has_stock = c.execute('SELECT 1 FROM stock LIMIT 1').fetchone()
    if has_mov and not has_stock:
        rebuild_stock(c)

def init():
    c = conn()
    c.executescript(SCHEMA)
    migrate(c)
    if not c.execute('SELECT 1 FROM users').fetchone():
        env_pw = os.environ.get('WMS_ADMIN_PASSWORD')
        pw = env_pw or secrets.token_urlsafe(12)
        add_user(c, 'admin', 'Administrador', 'admin', pw, must_change_pw=0 if env_pw else 1)
        audit(c, 'sistema', 'admin_criado')
        if not env_pw:
            # Grava a senha num arquivo só-dono (apagado na 1ª troca de senha) em vez de jogá-la em logs.
            try:
                fd = os.open(str(INIT_PW_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                    fh.write(f'Usuario: admin\nSenha: {pw}\n')
            except OSError as e:
                print('aviso: não foi possível gravar', INIT_PW_FILE, repr(e))
            # Só mostra a senha numa janela interativa (não vai parar no journal/arquivo de log)
            if sys.stdout is not None and sys.stdout.isatty():
                print(f'\n*** Usuário inicial: admin   Senha: {pw}\n*** Troca obrigatória de senha no primeiro acesso.\n')
            else:
                print(f'*** Usuário inicial "admin" criado. Senha em: {INIT_PW_FILE}')
    c.close()

def remove_init_pw_file():
    try:
        INIT_PW_FILE.unlink()
    except OSError:
        pass

def ip_trusted(c, ip, un):
    """True se este IP já fez login com sucesso neste usuário recentemente (consulta a auditoria)."""
    if not un:
        return False
    since = int((time.time() - TRUST_WINDOW) * 1000)
    return c.execute(
        "SELECT 1 FROM audit WHERE user=? AND action='login' AND detail=? AND ts>? LIMIT 1",
        (un, ip, since)
    ).fetchone() is not None

def clean(v, n=60):
    return re.sub(r'\s+', ' ', str(v if v is not None else '')).strip()[:n]

def _prune_fails(store, now):
    if len(store) > 500:
        for k in [k for k, (_, t0) in store.items() if now - t0 >= FAIL_WINDOW]:
            store.pop(k, None)

def _is_blocked(store, key, limit, now):
    rec = store.get(key)
    if not rec:
        return False
    n, t0 = rec
    if now - t0 >= FAIL_WINDOW:
        store.pop(key, None)
        return False
    return n >= limit

def _record_fail(store, key, now):
    _prune_fails(store, now)
    rec = store.get(key)
    if not rec or now - rec[1] >= FAIL_WINDOW:
        store[key] = (1, now)
    else:
        store[key] = (rec[0] + 1, rec[1])

class Err(Exception):
    def __init__(s, code, msg):
        s.code, s.msg = code, msg

class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    # No Windows, SO_REUSEADDR deixa DUAS instâncias escutarem a mesma porta sem erro; só usa em Linux/Mac.
    allow_reuse_address = os.name != 'nt'
    request_queue_size = 32

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._sem = threading.Semaphore(MAX_WORKERS)

    def process_request(self, request, client_address):
        if not self._sem.acquire(blocking=False):
            try:
                request.sendall(b'HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._sem.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._sem.release()

class H(BaseHTTPRequestHandler):
    server_version = 'WMS'

    def setup(self):
        super().setup()
        self.request.settimeout(SOCKET_TIMEOUT)

    def log_message(self, fmt, *args):
        if ACCESS_LOG:
            print(f'[{time.strftime("%Y-%m-%d %H:%M:%S")}] {self.ip()} {fmt % args}')

    def send_security_headers(self, ctype, clen=None, extra=None):
        self.send_header('Content-Type', ctype + ('; charset=utf-8' if ctype.startswith('text') or 'json' in ctype or 'javascript' in ctype else ''))
        if clen is not None:
            self.send_header('Content-Length', str(clen))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if HTTPS:
            self.send_header('Strict-Transport-Security', 'max-age=31536000')
        for k, v in (extra or {}).items():
            self.send_header(k, v)

    def out(self, code, body, ctype='application/json', extra=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_security_headers(ctype, len(body), extra)
        self.end_headers()
        self.wfile.write(body)

    def stream_file(self, path, ctype, extra=None):
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_security_headers(ctype, size, extra)
        self.end_headers()
        with open(path, 'rb') as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def ip(self):
        if TRUST_PROXY:
            xff = self.headers.get('X-Forwarded-For', '')
            if xff:
                # Usa o último IP adicionado pelo proxy reverso confiável (evita spoofing do 1º item)
                parts = [p.strip() for p in xff.split(',') if p.strip()]
                if parts:
                    return parts[-1][:64]
        return self.client_address[0]

    def user(self, c):
        ck = SimpleCookie()
        try:
            ck.load(self.headers.get('Cookie', ''))
        except Exception:
            return None
        t = ck.get('wms')
        if not t:
            return None
        return c.execute(
            'SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.exp>? AND u.active=1',
            (t.value, time.time())
        ).fetchone()

    def need(self, c, admin=False, allow_pw_change=False):
        u = self.user(c)
        if not u:
            raise Err(401, 'Sessão expirada. Entre novamente.')
        if not allow_pw_change and u['must_change_pw']:
            raise Err(403, 'Troca de senha obrigatória antes de continuar.')
        if admin and u['role'] != 'admin':
            raise Err(403, 'Apenas administradores podem fazer isso.')
        return u

    def body(self):
        if 'application/json' not in self.headers.get('Content-Type', ''):
            raise Err(415, 'Requisição inválida.')
        sfs = self.headers.get('Sec-Fetch-Site')
        if sfs and sfs not in ('same-origin', 'none'):
            raise Err(403, 'Origem não permitida.')
        o = self.headers.get('Origin')
        if o and urlparse(o).netloc != self.headers.get('Host'):
            raise Err(403, 'Origem não permitida.')
        raw_len = self.headers.get('Content-Length')
        if raw_len is None:
            n = 0
        else:
            try:
                n = int(raw_len)
            except ValueError:
                raise Err(400, 'Content-Length inválido.')
        if n < 0:
            raise Err(400, 'Content-Length inválido.')
        if n > MAX_BODY:
            raise Err(413, 'Requisição grande demais.')
        raw = self.rfile.read(n) if n else b'{}'
        try:
            d = json.loads(raw or b'{}')
        except ValueError:
            raise Err(400, 'JSON inválido.')
        if not isinstance(d, dict):
            raise Err(400, 'JSON inválido.')
        return d

    def handle_one(self, post):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        c = conn()
        try:
            if not post:
                if path in ('/', '/index.html'):
                    return self.out(200, (BASE / 'static/index.html').read_bytes(), 'text/html')
                if path == '/app.css':
                    return self.out(200, (BASE / 'static/app.css').read_bytes(), 'text/css')
                if path == '/app.js':
                    return self.out(200, (BASE / 'static/app.js').read_bytes(), 'application/javascript')
                if path == '/logo.jpg':
                    return self.out(200, (BASE / 'static/logo.jpg').read_bytes(), 'image/jpeg')
                if path == '/api/me':
                    u = self.need(c, allow_pw_change=True)
                    return self.out(200, {'user': {'id': u['id'], 'username': u['username'], 'name': u['name'], 'role': u['role'], 'must_change_pw': bool(u['must_change_pw'])}})
                if path == '/api/state':
                    return self.state(c)
                if path == '/api/movs':
                    return self.list_movs(c, qs)
                if path == '/api/audit':
                    return self.list_audit(c, qs)
                if path == '/api/users':
                    self.need(c, True)
                    users = [dict(r) for r in c.execute('SELECT id,username,name,role,active,must_change_pw FROM users ORDER BY username')]
                    return self.out(200, {'users': users})
                if path == '/api/export.csv':
                    return self.export(c)
                if path == '/api/backup':
                    return self.backup(c)
                raise Err(404, 'Não encontrado.')

            d = self.body()
            if path == '/api/login':
                return self.login(c, d)
            if path == '/api/logout':
                ck = SimpleCookie()
                try:
                    ck.load(self.headers.get('Cookie', ''))
                except Exception:
                    pass
                t = ck.get('wms')
                if t:
                    u = self.user(c)
                    c.execute('DELETE FROM sessions WHERE token=?', (t.value,))
                    if u:
                        audit(c, u['username'], 'logout', self.ip())
                return self.out(200, {'ok': 1}, extra={'Set-Cookie': 'wms=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict' + SECURE})
            if path == '/api/me/password':
                return self.change_own_password(c, d)
            if path == '/api/mov':
                return self.mov(c, d)
            if path in ('/api/cad', '/api/cad/del'):
                return self.handle_cad(c, path, d)
            if path == '/api/users':
                return self.create_user(c, d)
            if path == '/api/users/update':
                return self.update_user(c, d)
            raise Err(404, 'Não encontrado.')
        except Err as e:
            self.out(e.code, {'error': e.msg})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception:
            print(f'[{time.strftime("%Y-%m-%d %H:%M:%S")}] erro em {self.command} {path}:\n{traceback.format_exc()}')
            try:
                self.out(500, {'error': 'Erro interno do servidor.'})
            except OSError:
                pass
        finally:
            c.close()

    def do_GET(self):
        self.handle_one(False)

    def do_POST(self):
        self.handle_one(True)

    def login(self, c, d):
        ip = self.ip()
        un = clean(d.get('username'), 30).lower()
        pw = str(d.get('password') or '')
        now = time.time()

        with FAIL_LOCK:
            pair_blocked = _is_blocked(FAILS_PAIR, (ip, un), 5, now)
            wide_blocked = _is_blocked(FAILS_USER, un, 10, now) or _is_blocked(FAILS_IP, ip, 20, now)
        # O bloqueio por usuário e por IP não vale para um IP que já entrou neste usuário antes:
        # assim um atacante não consegue manter o admin (ou todos atrás do mesmo NAT) trancado.
        # O limite por par IP+usuário (5 erros) continua valendo sempre.
        if pair_blocked or (wide_blocked and not ip_trusted(c, ip, un)):
            raise Err(429, 'Muitas tentativas. Aguarde 5 minutos.')

        if len(pw) > 128:
            raise Err(401, 'Usuário ou senha incorretos.')

        u = c.execute('SELECT * FROM users WHERE username=? AND active=1', (un,)).fetchone()
        # Sempre executa scrypt para evitar enumeração de usuário por tempo de resposta
        salt = u['salt'] if u else DUMMY_SALT
        expected = u['pw'] if u else DUMMY_HASH
        digest = hpw(pw, salt)
        ok = hmac.compare_digest(digest, expected) and (u is not None)

        if not ok:
            with FAIL_LOCK:
                _record_fail(FAILS_PAIR, (ip, un), now)
                _record_fail(FAILS_IP, ip, now)
                if un:
                    _record_fail(FAILS_USER, un, now)
            audit(c, un or '(vazio)', 'login_falhou', ip)
            raise Err(401, 'Usuário ou senha incorretos.')

        with FAIL_LOCK:
            FAILS_PAIR.pop((ip, un), None)
            # Se o usuário está sob ataque (bloqueio geral ativo), o login do IP confiável não zera
            # o contador — senão cada login legítimo daria ao atacante mais 10 tentativas.
            if not wide_blocked:
                FAILS_USER.pop(un, None)

        c.execute('DELETE FROM sessions WHERE exp<?', (now,))
        tok = secrets.token_urlsafe(32)
        c.execute('INSERT INTO sessions VALUES(?,?,?)', (tok, u['id'], now + SESSION_S))
        audit(c, un, 'login', ip)
        self.out(
            200,
            {'user': {'id': u['id'], 'username': u['username'], 'name': u['name'], 'role': u['role'], 'must_change_pw': bool(u['must_change_pw'])}},
            extra={'Set-Cookie': f'wms={tok}; Path=/; Max-Age={SESSION_S}; HttpOnly; SameSite=Strict' + SECURE}
        )

    def change_own_password(self, c, d):
        u = self.need(c, allow_pw_change=True)
        cur_pw = str(d.get('current_password') or '')
        new_pw = str(d.get('new_password') or '')
        if len(cur_pw) > 128 or not hmac.compare_digest(hpw(cur_pw, u['salt']), u['pw']):
            raise Err(401, 'Senha atual incorreta.')
        check_pw_policy(new_pw)
        if hmac.compare_digest(cur_pw.encode('utf-8'), new_pw.encode('utf-8')):
            raise Err(400, 'A nova senha deve ser diferente da senha atual.')

        now = time.time()
        salt = secrets.token_bytes(16)
        tok = secrets.token_urlsafe(32)
        c.execute('BEGIN IMMEDIATE')
        try:
            c.execute('UPDATE users SET salt=?, pw=?, must_change_pw=0 WHERE id=?', (salt, hpw(new_pw, salt), u['id']))
            c.execute('DELETE FROM sessions WHERE user_id=?', (u['id'],))
            c.execute('INSERT INTO sessions VALUES(?,?,?)', (tok, u['id'], now + SESSION_S))
            audit(c, u['username'], 'user_own_pw', self.ip())
            c.execute('COMMIT')
        except BaseException:
            c.execute('ROLLBACK')
            raise
        if u['username'] == 'admin':
            remove_init_pw_file()

        self.out(
            200,
            {'ok': 1, 'user': {'id': u['id'], 'username': u['username'], 'name': u['name'], 'role': u['role'], 'must_change_pw': False}},
            extra={'Set-Cookie': f'wms={tok}; Path=/; Max-Age={SESSION_S}; HttpOnly; SameSite=Strict' + SECURE}
        )

    def handle_cad(self, c, path, d):
        u = self.need(c, True)
        k, it = d.get('kind'), clean(d.get('item')).upper()
        if k not in KINDS or not it:
            raise Err(400, 'Item inválido.')
        if path == '/api/cad':
            c.execute('INSERT INTO cad(kind,item,active) VALUES(?,?,1) ON CONFLICT(kind,item) DO UPDATE SET active=1', (k, it))
            audit(c, u['username'], 'cad_add', f'{k}:{it}')
            return self.out(200, {'ok': 1, 'mode': 'added'})

        col = {'hibrido': 'hib', 'contrato': 'con', 'peneira': 'pen', 'motivo': 'mot'}[k]
        used = c.execute(f'SELECT 1 FROM mov WHERE {col}=? LIMIT 1', (it,)).fetchone()
        if used:
            c.execute('UPDATE cad SET active=0 WHERE kind=? AND item=?', (k, it))
            audit(c, u['username'], 'cad_deactivate', f'{k}:{it}')
            return self.out(200, {'ok': 1, 'mode': 'deactivated'})
        c.execute('DELETE FROM cad WHERE kind=? AND item=?', (k, it))
        audit(c, u['username'], 'cad_del', f'{k}:{it}')
        return self.out(200, {'ok': 1, 'mode': 'deleted'})

    def create_user(self, c, d):
        u = self.need(c, True)
        un = clean(d.get('username'), 30).lower()
        name = clean(d.get('name'))
        role = d.get('role')
        pw = str(d.get('password') or '')
        if not re.fullmatch(r'[a-z0-9._-]{3,30}', un) or not name or role not in ('admin', 'operador'):
            raise Err(400, 'Informe usuário (3 a 30 letras/números), nome e perfil.')
        check_pw_policy(pw)
        try:
            add_user(c, un, name, role, pw, must_change_pw=1)
        except sqlite3.IntegrityError:
            raise Err(409, 'Esse usuário já existe.')
        audit(c, u['username'], 'user_add', f'{un}:{role}')
        return self.out(200, {'ok': 1})

    def update_user(self, c, d):
        u = self.need(c, True)
        try:
            uid = int(d.get('id'))
        except (TypeError, ValueError):
            raise Err(400, 'ID de usuário inválido.')
        # 1) Valida TUDO antes de gravar qualquer coisa (antes, um erro no meio deixava a alteração pela metade)
        pw_hash = nm = new_role = act = None
        if 'password' in d:
            pw = str(d['password'])
            check_pw_policy(pw)
            salt = secrets.token_bytes(16)
            pw_hash = (salt, hpw(pw, salt))   # scrypt fora da transação para não segurar o banco travado
        if 'name' in d:
            nm = clean(d.get('name'))
            if not nm:
                raise Err(400, 'Nome inválido.')
        if 'role' in d:
            new_role = d.get('role')
            if new_role not in ('admin', 'operador'):
                raise Err(400, 'Perfil inválido.')
            if uid == u['id'] and new_role != 'admin':
                raise Err(400, 'Você não pode remover o próprio perfil de administrador.')
        if 'active' in d:
            act = 1 if d['active'] else 0
            if uid == u['id'] and not act:
                raise Err(400, 'Você não pode desativar o próprio usuário.')

        # 2) Grava tudo numa única transação; a regra "ao menos um admin ativo" é checada dentro dela
        c.execute('BEGIN IMMEDIATE')
        try:
            t = c.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
            if not t:
                raise Err(404, 'Usuário não encontrado.')
            final_role = new_role if new_role is not None else t['role']
            final_active = act if act is not None else t['active']
            if t['role'] == 'admin' and t['active'] and (final_role != 'admin' or not final_active):
                admins = c.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1").fetchone()[0]
                if admins <= 1:
                    raise Err(400, 'Deve existir ao menos um administrador ativo.')

            if pw_hash is not None:
                must_chg = 0 if uid == u['id'] else 1
                c.execute('UPDATE users SET salt=?, pw=?, must_change_pw=? WHERE id=?', (pw_hash[0], pw_hash[1], must_chg, uid))
                c.execute('DELETE FROM sessions WHERE user_id=?', (uid,))
                audit(c, u['username'], 'user_pw', t['username'])
            if nm is not None:
                c.execute('UPDATE users SET name=? WHERE id=?', (nm, uid))
                audit(c, u['username'], 'user_name', f'{t["username"]}:{nm}')
            if new_role is not None:
                c.execute('UPDATE users SET role=? WHERE id=?', (new_role, uid))
                audit(c, u['username'], 'user_role', f'{t["username"]}:{new_role}')
            if act is not None:
                c.execute('UPDATE users SET active=? WHERE id=?', (act, uid))
                if not act:
                    c.execute('DELETE FROM sessions WHERE user_id=?', (uid,))
                audit(c, u['username'], 'user_active', f'{t["username"]}:{act}')
            c.execute('COMMIT')
        except BaseException:
            c.execute('ROLLBACK')
            raise
        if pw_hash is not None and t['username'] == 'admin':
            remove_init_pw_file()   # a senha inicial deixou de valer

        return self.out(200, {'ok': 1})

    def state(self, c):
        u = self.need(c)
        cad = {k: [r['item'] for r in c.execute('SELECT item FROM cad WHERE kind=? AND active=1 ORDER BY item', (k,))] for k in KINDS}
        cad_inactive = (
            {k: [r['item'] for r in c.execute('SELECT item FROM cad WHERE kind=? AND active=0 ORDER BY item', (k,))] for k in KINDS}
            if u['role'] == 'admin' else {}
        )
        movs = [dict(r) for r in c.execute('SELECT * FROM mov ORDER BY id DESC LIMIT 200')]
        movs_total = c.execute('SELECT COUNT(*) FROM mov').fetchone()[0]
        sal = [
            {
                'mat': r['mat'], 'lote': r['lote'], 'un': r['un'],
                'setor': r['setor'], 'rua': r['rua'], 'emb': r['emb'],
                'qtd': round(r['qtd_cents'] / 100.0, 2), 'vol': r['vol'],
                'hib': r['hib'], 'pen': r['pen'], 'con': r['con']
            }
            for r in c.execute('SELECT * FROM stock WHERE qtd_cents>0 ORDER BY mat, lote, setor, rua, emb')
        ]
        self.out(200, {'cad': cad, 'cad_inactive': cad_inactive, 'movs': movs, 'movs_total': movs_total, 'saldos': sal})

    def list_movs(self, c, qs):
        self.need(c)
        q = clean((qs.get('q') or [''])[0], 100)
        try:
            limit = max(1, min(500, int((qs.get('limit') or ['100'])[0])))
            offset = max(0, int((qs.get('offset') or ['0'])[0]))
        except ValueError:
            raise Err(400, 'Parâmetros de paginação inválidos.')
        if q:
            pat = f'%{q}%'
            where = 'WHERE lote LIKE ? OR hib LIKE ? OR con LIKE ? OR pen LIKE ? OR mot LIKE ? OR tipo LIKE ? OR user LIKE ? OR setor LIKE ? OR rua LIKE ? OR mat LIKE ?'
            params = (pat,) * 10
            total = c.execute(f'SELECT COUNT(*) FROM mov {where}', params).fetchone()[0]
            rows = [dict(r) for r in c.execute(f'SELECT * FROM mov {where} ORDER BY id DESC LIMIT ? OFFSET ?', params + (limit, offset))]
        else:
            total = c.execute('SELECT COUNT(*) FROM mov').fetchone()[0]
            rows = [dict(r) for r in c.execute('SELECT * FROM mov ORDER BY id DESC LIMIT ? OFFSET ?', (limit, offset))]
        self.out(200, {'movs': rows, 'total': total, 'offset': offset, 'limit': limit})

    def list_audit(self, c, qs):
        self.need(c, True)
        q = clean((qs.get('q') or [''])[0], 100)
        try:
            limit = max(1, min(500, int((qs.get('limit') or ['200'])[0])))
            offset = max(0, int((qs.get('offset') or ['0'])[0]))
        except ValueError:
            raise Err(400, 'Parâmetros inválidos.')
        if q:
            pat = f'%{q}%'
            where = 'WHERE user LIKE ? OR action LIKE ? OR detail LIKE ?'
            params = (pat, pat, pat)
            total = c.execute(f'SELECT COUNT(*) FROM audit {where}', params).fetchone()[0]
            rows = [dict(r) for r in c.execute(f'SELECT * FROM audit {where} ORDER BY id DESC LIMIT ? OFFSET ?', params + (limit, offset))]
        else:
            total = c.execute('SELECT COUNT(*) FROM audit').fetchone()[0]
            rows = [dict(r) for r in c.execute('SELECT * FROM audit ORDER BY id DESC LIMIT ? OFFSET ?', (limit, offset))]
        self.out(200, {'audit': rows, 'total': total, 'offset': offset, 'limit': limit})

    def mov(self, c, d):
        u = self.need(c)
        t = TYPES.get(d.get('tid'))
        if not t:
            raise Err(400, 'Tipo de movimento inválido.')
        k, sign, mat, tipo = t
        mat = mat or d.get('mat')
        if mat not in MATS:
            raise Err(400, 'Escolha o material do ajuste.')
        lote = clean(d.get('lote')).upper()
        setor = clean(d.get('setor')).upper()
        rua = clean(d.get('rua')).upper()
        if not (lote and setor and rua):
            raise Err(400, 'Preencha lote, setor e rua.')
        emb, un = d.get('emb'), d.get('un')
        if emb not in EMBS or un not in ('KG', 'SC'):
            raise Err(400, 'Embalagem ou unidade inválida.')
        try:
            raw_q = float(d.get('qtd'))
            vol = int(d.get('vol'))
        except (TypeError, ValueError):
            raise Err(400, 'Quantidade e volumes devem ser números.')
        if not math.isfinite(raw_q) or raw_q <= 0 or raw_q > 1e9 or vol < 1 or vol > 10**7:
            raise Err(400, 'Quantidade e volumes devem ser maiores que zero.')
        q_cents = int(round(raw_q * 100))
        if q_cents < 1 or abs(raw_q * 100 - q_cents) > 1e-4:
            raise Err(400, 'Quantidade deve ter no máximo 2 casas decimais.')
        q = q_cents / 100.0

        f = {}
        for key, kind in (('hib', 'hibrido'), ('pen', 'peneira'), ('con', 'contrato'), ('mot', 'motivo')):
            f[key] = clean(d.get(key)).upper()
            if not f[key]:
                raise Err(400, f'Informe {LBL[kind].lower()}.')

        # Motivo precisa estar sempre ativo no cadastro
        if not c.execute("SELECT 1 FROM cad WHERE kind='motivo' AND item=? AND active=1", (f['mot'],)).fetchone():
            raise Err(400, 'Motivo não cadastrado ou inativo.')

        c.execute('BEGIN IMMEDIATE')
        try:
            pos = c.execute(
                'SELECT * FROM stock WHERE mat=? AND lote=? AND un=? AND setor=? AND rua=? AND emb=?',
                (mat, lote, un, setor, rua, emb)
            ).fetchone()

            if sign < 0:
                if not pos or pos['qtd_cents'] <= 0:
                    raise Err(409, f'Sem saldo disponível no endereço {setor}/{rua} ({emb}) para o lote {lote}.')
                # Para baixas, permite itens de cadastro já desativados se pertencerem ao lote em estoque
                for key, kind in (('hib', 'hibrido'), ('pen', 'peneira'), ('con', 'contrato')):
                    if f[key] != pos[key]:
                        raise Err(400, f'{LBL[kind]} divergente do estoque atual neste endereço ({pos[key]}).')
                cur_q, cur_v = int(pos['qtd_cents']), int(pos['vol'])
                if q_cents > cur_q:
                    raise Err(409, f'Saldo insuficiente: {cur_q / 100:g} {un} disponíveis no lote {lote} ({setor}/{rua}, {emb}).')
                if vol > cur_v:
                    raise Err(409, f'Volumes insuficientes: {cur_v} disponíveis no lote {lote} ({setor}/{rua}, {emb}).')
                if q_cents == cur_q and vol != cur_v:
                    raise Err(409, f'Ao zerar a quantidade deste endereço, baixe todos os {cur_v} volumes restantes.')
                if vol == cur_v and q_cents != cur_q:
                    raise Err(409, 'Não é possível zerar todos os volumes mantendo saldo de quantidade.')
                new_q, new_v = cur_q - q_cents, cur_v - vol
            else:
                if pos and pos['qtd_cents'] > 0:
                    for key, kind in (('hib', 'hibrido'), ('pen', 'peneira'), ('con', 'contrato')):
                        if f[key] != pos[key]:
                            raise Err(400, f'Já existe saldo para este lote/endereço com {LBL[kind].lower()} "{pos[key]}".')
                    new_q, new_v = int(pos['qtd_cents']) + q_cents, int(pos['vol']) + vol
                else:
                    for key, kind in (('hib', 'hibrido'), ('pen', 'peneira'), ('con', 'contrato')):
                        if not c.execute('SELECT 1 FROM cad WHERE kind=? AND item=? AND active=1', (kind, f[key])).fetchone():
                            raise Err(400, f'{LBL[kind]} não cadastrado ou inativo.')
                    new_q, new_v = q_cents, vol

            c.execute(
                'INSERT INTO mov(ts,tid,tipo,k,sign,mat,lote,hib,pen,con,emb,qtd,un,vol,setor,rua,mot,user_id,user) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (int(time.time() * 1000), d['tid'], tipo, k, sign, mat, lote, f['hib'], f['pen'], f['con'], emb, q, un, vol, setor, rua, f['mot'], u['id'], u['name'])
            )
            if new_q == 0:
                c.execute('DELETE FROM stock WHERE mat=? AND lote=? AND un=? AND setor=? AND rua=? AND emb=?',
                          (mat, lote, un, setor, rua, emb))
            else:
                c.execute(
                    """INSERT INTO stock(mat,lote,un,setor,rua,emb,qtd_cents,vol,hib,pen,con) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(mat,lote,un,setor,rua,emb) DO UPDATE SET qtd_cents=excluded.qtd_cents, vol=excluded.vol""",
                    (mat, lote, un, setor, rua, emb, new_q, new_v, f['hib'], f['pen'], f['con'])
                )
            audit(c, u['username'], 'mov', f'{tipo} {lote} {q:g} {un} ({vol} vol) {setor}/{rua}')
            c.execute('COMMIT')
        except BaseException:
            c.execute('ROLLBACK')
            raise
        self.out(200, {'ok': 1, 'lote': lote})

    def export(self, c):
        u = self.need(c, True)
        fd, p = tempfile.mkstemp(suffix='.csv')
        os.close(fd)
        try:
            with open(p, 'w', encoding='utf-8-sig', newline='') as fh:
                w = csv.writer(fh, delimiter=';')
                cols = ['id', 'ts', 'tipo', 'mat', 'lote', 'hib', 'pen', 'con', 'emb', 'qtd', 'un', 'vol', 'setor', 'rua', 'mot', 'user']
                w.writerow(['ID', 'Data/hora', 'Movimento', 'Material', 'Lote', 'Híbrido', 'Peneira', 'Contrato', 'Embalagem', 'Quantidade (com sinal)', 'Un.', 'Volumes', 'Setor', 'Rua', 'Motivo', 'Responsável'])
                for r in c.execute('SELECT *, sign*qtd AS sq FROM mov ORDER BY id'):
                    row = [r['id'], time.strftime('%d/%m/%Y %H:%M:%S', time.localtime(r['ts'] / 1000))]
                    row += [("'" + str(r[x]) if str(r[x])[:1] in '=+-@\t\r' else r[x]) for x in cols[2:9]]
                    row += [f'{r["sq"]:.2f}'.replace('.', ','), r['un'], r['vol']]
                    row += [("'" + str(r[x]) if str(r[x])[:1] in '=+-@\t\r' else r[x]) for x in ('setor', 'rua', 'mot', 'user')]
                    w.writerow(row)
            audit(c, u['username'], 'export_csv', self.ip())
            self.stream_file(p, 'text/csv', {'Content-Disposition': 'attachment; filename="movimentos.csv"'})
        finally:
            if os.path.exists(p):
                os.unlink(p)

    def backup(self, c):
        u = self.need(c, True)
        fd, p = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        try:
            b = sqlite3.connect(p, timeout=15)
            try:
                c.backup(b)
                chk = b.execute('PRAGMA quick_check').fetchone()
                if not chk or chk[0] != 'ok':
                    raise RuntimeError('Falha na verificação de integridade do backup.')
            finally:
                b.close()
            audit(c, u['username'], 'backup', self.ip())
            self.stream_file(p, 'application/octet-stream', {'Content-Disposition': f'attachment; filename="wms-backup-{time.strftime("%Y%m%d-%H%M%S")}.db"'})
        finally:
            if os.path.exists(p):
                os.unlink(p)

EXIT_PORT_IN_USE = 3

if __name__ == '__main__':
    # --log ARQUIVO: grava a saída num arquivo (usado quando roda em segundo plano, sem janela)
    if '--log' in sys.argv[1:]:
        i = sys.argv.index('--log')
        if i + 1 >= len(sys.argv):
            sys.exit('uso: server.py [--log ARQUIVO]')
        lp = Path(sys.argv[i + 1])
        lp.parent.mkdir(parents=True, exist_ok=True)
        if lp.exists() and lp.stat().st_size > 5 * 1024 * 1024:   # rotação simples: guarda 1 arquivo antigo
            lp.replace(lp.with_suffix(lp.suffix + '.1'))
        sys.stdout = sys.stderr = open(lp, 'a', encoding='utf-8', buffering=1)
        print(f'--- [{time.strftime("%Y-%m-%d %H:%M:%S")}] iniciando (pid {os.getpid()})')
    init()
    try:
        srv = BoundedThreadingHTTPServer((HOST, PORT), H)
    except OSError as e:
        print(f'Não foi possível usar a porta {PORT}: {e}\n'
              f'O WMS provavelmente já está rodando (talvez em segundo plano). Feche a outra instância ou use WMS_PORT.')
        sys.exit(EXIT_PORT_IN_USE)
    print(f'WMS rodando em http://{HOST}:{PORT}  (banco: {DB})')
    srv.serve_forever()
