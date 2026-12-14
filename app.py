import hmac, json, sqlite3, threading, time, re, unicodedata, hashlib, urllib.request, urllib.parse, xml.etree.ElementTree as ET, webbrowser, os
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

ROOT=Path(__file__).resolve().parent
DB=Path(os.environ.get('RADAR_DB',str(ROOT/'radar.db')))
ADMIN_KEY=os.environ.get('RADAR_ADMIN_KEY','')
HOST=os.environ.get('HOST','127.0.0.1')
PORT=int(os.environ.get('PORT','8765'))
INTERVAL=120
lock=threading.Lock()
state={'running':False,'last':None,'next':None,'status':{}}

def db():
    c=sqlite3.connect(DB,timeout=15); c.row_factory=sqlite3.Row; return c

def init():
    DB.parent.mkdir(parents=True,exist_ok=True)
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS teams(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT UNIQUE,query TEXT NOT NULL); CREATE TABLE IF NOT EXISTS news(id TEXT PRIMARY KEY,team_id INTEGER,title TEXT,source TEXT,url TEXT,published TEXT,found TEXT,category TEXT,seen INTEGER DEFAULT 0);''')
        # Seed only on the first initialization, not after user removes all teams.
        c.execute('CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY)')
        if not c.execute("SELECT 1 FROM meta WHERE key='initialized'").fetchone():
            c.execute('INSERT INTO teams(name,query) VALUES (?,?)',('Volta Redonda','"Volta Redonda" futebol OR "Voltaço"'))
            c.execute("INSERT INTO meta VALUES ('initialized')")

def norm(s): return ''.join(x for x in unicodedata.normalize('NFKD',s.lower()) if not unicodedata.combining(x))
def category(title):
    t=norm(title)
    for name,words in [('Lesões e desfalques',['lesao','lesion','desfalque','machuc','departamento medico','suspens','fora do jogo']),('Mercado',['contrat','reforco','mercado','negocia','transfer','renova','emprestimo','sondagem','rescisao']),('Escalação e treino',['escalac','escalado','treino','treinamento','provavel time','preparacao','coletivo']),('Comissão técnica',['treinador','tecnico','comissao tecnica','demit','auxiliar']),('Jogos e resultados',['vence','venceu','derrota','empate','placar','confronto','rodada','estreia','jogo','partida','classifica'])]:
        if any(w in t for w in words): return name
    return 'Geral'

def now(): return datetime.now(timezone.utc).isoformat()
def feed_url(query): return 'https://news.google.com/rss/search?'+urllib.parse.urlencode({'q':query+' when:7d','hl':'pt-BR','gl':'BR','ceid':'BR:pt-419'})
def parse_feed(raw,tid):
    result=[]
    for item in ET.fromstring(raw).findall('./channel/item'):
        title=(item.findtext('title') or '').strip(); source=(item.findtext('source') or 'Não informado').strip(); url=(item.findtext('link') or '').strip()
        if not title or urllib.parse.urlparse(url).scheme not in ('https','http'): continue
        suffix=' - '+source
        if title.endswith(suffix): title=title[:-len(suffix)]
        try: published=parsedate_to_datetime(item.findtext('pubDate')).astimezone(timezone.utc).isoformat()
        except Exception: published=None
        # Stable per team and publisher/title even when Google changes the redirect.
        ident=hashlib.sha256(f'{tid}|{norm(source)}|{norm(title)}'.encode()).hexdigest()
        result.append((ident,tid,title,source,url,published,now(),category(title)))
    return result

def fetch(team):
    tid=team['id']
    try:
        req=urllib.request.Request(feed_url(team['query']),headers={'User-Agent':'Mozilla/5.0 (compatible; RadarFutebol/1.0)','Accept':'application/rss+xml, application/xml, text/xml'})
        with urllib.request.urlopen(req,timeout=18) as r: data=r.read(4_000_000)
        rows=parse_feed(data,tid)
        with db() as c:
            if not c.execute('SELECT 1 FROM teams WHERE id=?',(tid,)).fetchone(): return tid,{'ok':True,'count':0,'new':0}
            before=c.total_changes
            c.executemany('INSERT OR IGNORE INTO news(id,team_id,title,source,url,published,found,category) VALUES (?,?,?,?,?,?,?,?)',rows)
            new=c.total_changes-before
        return tid,{'ok':True,'count':len(rows),'new':new,'at':now()}
    except Exception as e: return tid,{'ok':False,'error':str(e),'at':now()}

def refresh():
    try:
        with db() as c: teams=[dict(x) for x in c.execute('SELECT * FROM teams')]
        with ThreadPoolExecutor(max_workers=5) as pool: results=dict(pool.map(fetch,teams))
        with lock: state['status']=results; state['last']=now(); state['next']=time.time()+INTERVAL
    finally:
        with lock: state['running']=False

def start_refresh():
    with lock:
        if state['running']: return False
        state['running']=True
    threading.Thread(target=refresh,daemon=True).start(); return True

def loop():
    while True:
        with lock: due=not state['running'] and (state['next'] is None or time.time()>=state['next'])
        if due: start_refresh()
        time.sleep(2)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def send_json(self,data,code=200):
        raw=json.dumps(data,ensure_ascii=False).encode(); self.send_response(code); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        if self.path in ('/','/tv','/admin'):
            raw=(ROOT/('tv.html' if self.path=='/tv' else 'index.html')).read_bytes(); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
        if self.path=='/health': return self.send_json({'ok':True})
        if self.path=='/api/data':
            with db() as c:
                teams=[dict(x) for x in c.execute('SELECT * FROM teams ORDER BY name')]; news=[dict(x) for x in c.execute('SELECT n.* FROM news n JOIN teams t ON t.id=n.team_id ORDER BY COALESCE(published,found) DESC LIMIT 2500')]
            with lock: status=json.loads(json.dumps(state))
            self.send_json({'teams':teams,'news':news,'state':status,'interval':INTERVAL}); return
        self.send_json({'error':'Não encontrado'},404)
    def do_POST(self):
        # All mutations require the server-side secret; read endpoints remain public.
        if not ADMIN_KEY or not hmac.compare_digest(self.headers.get('X-Admin-Key','').encode(),ADMIN_KEY.encode()):
            return self.send_json({'error':'Acesso administrativo necessário.'},403)
        try:
            if self.headers.get_content_type()!='application/json': return self.send_json({'error':'JSON necessário'},415)
            length=int(self.headers.get('Content-Length','0'))
            if length>12000: return self.send_json({'error':'Dados muito grandes'},413)
            data=json.loads(self.rfile.read(length) or b'{}')
            with db() as c:
                if self.path=='/api/team':
                    name=str(data.get('name','')).strip()[:100]; query=str(data.get('query','')).strip()[:250]
                    if not name: raise ValueError('Informe o nome da equipe.')
                    query=query or '"'+name.replace('"','')+'" futebol'
                    if c.execute('SELECT COUNT(*) FROM teams').fetchone()[0]>=30: raise ValueError('Limite de 30 equipes.')
                    c.execute('INSERT INTO teams(name,query) VALUES (?,?)',(name,query))
                elif self.path=='/api/delete':
                    tid=int(data['id']); c.execute('DELETE FROM news WHERE team_id=?',(tid,)); c.execute('DELETE FROM teams WHERE id=?',(tid,))
                elif self.path=='/api/seen': c.execute('UPDATE news SET seen=1 WHERE id=?',(str(data['id']),))
                elif self.path=='/api/seen_all': c.execute('UPDATE news SET seen=1')
                elif self.path!='/api/refresh': return self.send_json({'error':'Não encontrado'},404)
            if self.path in ('/api/team','/api/refresh'):
                if not start_refresh() and self.path=='/api/team':
                    # Next regular cycle will include the new team.
                    pass
            self.send_json({'ok':True})
        except sqlite3.IntegrityError: self.send_json({'error':'Esta equipe já está cadastrada.'},400)
        except Exception as e: self.send_json({'error':str(e)},400)

if __name__=='__main__':
    init(); server=ThreadingHTTPServer((HOST,PORT),Handler); threading.Thread(target=loop,daemon=True).start()
    print(f'RADAR FUTEBOL | porta {PORT}',flush=True)
    if HOST=='127.0.0.1' and os.environ.get('RADAR_OPEN_BROWSER')=='1': threading.Timer(0.8,lambda:webbrowser.open(f'http://127.0.0.1:{PORT}')).start()
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()
