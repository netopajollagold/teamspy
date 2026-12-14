import base64, binascii, hmac, json, sqlite3, threading, time, re, unicodedata, hashlib, urllib.request, urllib.parse, xml.etree.ElementTree as ET, webbrowser, os
from pathlib import Path
from html.parser import HTMLParser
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
state={'running':False,'last':None,'next':None,'status':{},'started':None,'error':None}
BOOT=time.time()
DEFAULT_BRAND={'title':'TEAMSPY · RADAR FUTEBOL','icon':'TS','custom':''}
ICONS={'TS','⚽','🎯','📡','📊','🏆','🛡️','🦅'}
MAX_ICON=250*1024

def db():
    c=sqlite3.connect(DB,timeout=15); c.row_factory=sqlite3.Row; return c

def init():
    DB.parent.mkdir(parents=True,exist_ok=True)
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS teams(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT UNIQUE,query TEXT NOT NULL); CREATE TABLE IF NOT EXISTS news(id TEXT PRIMARY KEY,team_id INTEGER,title TEXT,source TEXT,url TEXT,published TEXT,found TEXT,category TEXT,seen INTEGER DEFAULT 0);''')
        if 'competitions' not in {r[1] for r in c.execute('PRAGMA table_info(teams)')}: c.execute("ALTER TABLE teams ADD COLUMN competitions TEXT NOT NULL DEFAULT ''")
        if 'image' not in {r[1] for r in c.execute('PRAGMA table_info(news)')}: c.execute("ALTER TABLE news ADD COLUMN image TEXT NOT NULL DEFAULT ''")
        # Seed only on the first initialization, not after user removes all teams.
        c.execute('CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY)')
        c.execute('CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        if not c.execute("SELECT 1 FROM meta WHERE key='initialized'").fetchone():
            c.execute('INSERT INTO teams(name,query) VALUES (?,?)',('Volta Redonda','"Volta Redonda" futebol OR "Voltaço"'))
            c.execute("INSERT INTO meta VALUES ('initialized')")

def get_brand(c):
    row=c.execute("SELECT value FROM settings WHERE key='brand'").fetchone()
    return json.loads(row[0]) if row else DEFAULT_BRAND.copy()

def public_brand(b):
    return {'title':b['title'],'icon':b['icon'],'image':('/api/brand-icon?v='+hashlib.sha256(b['custom'].encode()).hexdigest()[:16]) if b['custom'] else ''}

def checked_icon(value):
    if not value: return ''
    if not isinstance(value,str): raise ValueError('Imagem inválida.')
    m=re.fullmatch(r'data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)',value)
    if not m: raise ValueError('Use PNG, JPG ou WebP.')
    try: raw=base64.b64decode(m[2],validate=True)
    except binascii.Error: raise ValueError('Imagem inválida.')
    if not raw or len(raw)>MAX_ICON: raise ValueError('Imagem deve ter até 250 KB.')
    kind=m[1]
    if not ((kind=='png' and raw.startswith(b'\x89PNG\r\n\x1a\n')) or (kind=='jpeg' and raw.startswith(b'\xff\xd8\xff')) or (kind=='webp' and raw.startswith(b'RIFF') and raw[8:12]==b'WEBP')): raise ValueError('Formato de imagem inválido.')
    return value

def norm(s): return ''.join(x for x in unicodedata.normalize('NFKD',s.lower()) if not unicodedata.combining(x))
def category(title):
    t=norm(title)
    for name,words in [('Lesões e desfalques',['lesao','lesion','desfalque','machuc','departamento medico','suspens','fora do jogo']),('Mercado',['contrat','reforco','mercado','negocia','transfer','renova','emprestimo','sondagem','rescisao']),('Escalação e treino',['escalac','escalado','treino','treinamento','provavel time','preparacao','coletivo']),('Comissão técnica',['treinador','tecnico','comissao tecnica','demit','auxiliar']),('Jogos e resultados',['vence','venceu','derrota','empate','placar','confronto','rodada','estreia','jogo','partida','classifica'])]:
        if any(w in t for w in words): return name
    return 'Geral'

def now(): return datetime.now(timezone.utc).isoformat()
def feed_url(query): return 'https://news.google.com/rss/search?'+urllib.parse.urlencode({'q':query+' when:7d','hl':'pt-BR','gl':'BR','ceid':'BR:pt-419'})
class ImgParser(HTMLParser):
    def __init__(self): super().__init__(); self.urls=[]
    def handle_starttag(self,tag,attrs):
        if tag=='img':
            a=dict(attrs); self.urls.append(a.get('data-src') or a.get('src') or '')

def image_url(value):
    value=(value or '').strip()
    if value.startswith('//'): value='https:'+value
    try:
        u=urllib.parse.urlparse(value)
        if u.scheme=='https' and u.hostname and not u.username and not u.password and len(value)<2000 and not any(x in u.path.lower() for x in ('favicon','pixel','tracking','logo')): return value
    except ValueError: pass
    return ''

def item_image(item):
    for n in item.iter():
        tag=n.tag.split('}')[-1]
        if tag in ('thumbnail','content','enclosure') and (tag=='thumbnail' or n.get('medium')=='image' or (n.get('type') or '').startswith('image/')):
            url=image_url(n.get('url'))
            if url: return url
    for n in item:
        if n.tag.split('}')[-1] in ('description','encoded','content'):
            parser=ImgParser()
            try: parser.feed(n.text or '')
            except Exception: continue
            for candidate in parser.urls:
                url=image_url(candidate)
                if url: return url
    return ''

def competition_labels(value):
    return ', '.join(dict.fromkeys(x.strip()[:80] for x in str(value or '').split(',') if x.strip()))[:500]

def parse_feed(raw,tid,default_source='Não informado'):
    result=[]
    for item in ET.fromstring(raw).findall('./channel/item'):
        title=(item.findtext('title') or '').strip(); source=(item.findtext('source') or default_source).strip(); url=(item.findtext('link') or '').strip()
        if not title or urllib.parse.urlparse(url).scheme not in ('https','http'): continue
        suffix=' - '+source
        if title.endswith(suffix): title=title[:-len(suffix)]
        try: published=parsedate_to_datetime(item.findtext('pubDate')).astimezone(timezone.utc).isoformat()
        except Exception: published=None
        # Stable per team and publisher/title even when Google changes the redirect.
        ident=hashlib.sha256(f'{tid}|{norm(source)}|{norm(title)}'.encode()).hexdigest()
        result.append((ident,tid,title,source,url,published,now(),category(title),item_image(item)))
    return result

def store_rows(c,rows):
    before=c.total_changes
    c.executemany('INSERT OR IGNORE INTO news(id,team_id,title,source,url,published,found,category,image) VALUES (?,?,?,?,?,?,?,?,?)',rows)
    added=c.total_changes-before
    c.executemany("UPDATE news SET image=? WHERE id=? AND image=''",[(r[8],r[0]) for r in rows if r[8]])
    return added

def ge_enrich():
    # Only exact normalized headline matches, and only existing GE articles.
    try:
        req=urllib.request.Request('https://pox.globo.com/rss/ge/',headers={'User-Agent':'Mozilla/5.0','Accept':'application/rss+xml, application/xml, text/xml'})
        with urllib.request.urlopen(req,timeout=12) as r: raw=r.read(4_000_000)
        images={norm(r[2]):r[8] for r in parse_feed(raw,0,'ge') if r[8]}
        with db() as c:
            updates=[(images[norm(r['title'])],r['id']) for r in c.execute("SELECT id,title,source FROM news WHERE image='' ORDER BY found DESC LIMIT 2500") if norm(r['title']) in images and (norm(r['source']) in ('ge','ge.globo','ge.globo.com','globo esporte','globoesporte.com') or norm(r['source']).startswith('ge -'))]
            c.executemany('UPDATE news SET image=? WHERE id=?',updates)
        return {'ok':True,'count':len(updates)}
    except Exception as e: return {'ok':False,'error':str(e)}

def fetch(team):
    tid=team['id']
    try:
        req=urllib.request.Request(feed_url(team['query']),headers={'User-Agent':'Mozilla/5.0 (compatible; RadarFutebol/1.0)','Accept':'application/rss+xml, application/xml, text/xml'})
        with urllib.request.urlopen(req,timeout=18) as r: data=r.read(4_000_000)
        rows=parse_feed(data,tid)
        with db() as c:
            if not c.execute('SELECT 1 FROM teams WHERE id=?',(tid,)).fetchone(): return tid,{'ok':True,'count':0,'new':0}
            new=store_rows(c,rows)
        return tid,{'ok':True,'count':len(rows),'new':new,'at':now()}
    except Exception as e: return tid,{'ok':False,'error':str(e),'at':now()}

def refresh():
    try:
        with db() as c: teams=[dict(x) for x in c.execute('SELECT * FROM teams')]
        with ThreadPoolExecutor(max_workers=5) as pool: results=dict(pool.map(fetch,teams))
        images=ge_enrich() if teams else {'ok':True,'count':0}
        with lock: state['images']=images; state['status']=results; state['last']=now(); state['next']=time.time()+INTERVAL; state['error']=None
    except Exception as e:
        with lock: state['error']=str(e); state['next']=time.time()+INTERVAL
    finally:
        with lock: state['running']=False

def start_refresh():
    with lock:
        if state['running']: return False
        state['running']=True; state['started']=time.time()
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
            raw=(ROOT/('tv.html' if self.path=='/tv' else 'index.html')).read_bytes(); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Cache-Control','no-cache'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
        if self.path=='/health': return self.send_json({'ok':True})
        if urllib.parse.urlsplit(self.path).path=='/api/brand-icon':
            with db() as c: value=get_brand(c)['custom']
            if not value: return self.send_json({'error':'Sem imagem personalizada'},404)
            head,encoded=value.split(',',1); raw=base64.b64decode(encoded); self.send_response(200); self.send_header('Content-Type',head[5:].split(';')[0]); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Cache-Control','no-cache'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
        if self.path=='/api/data':
            with db() as c:
                brand=public_brand(get_brand(c)); teams=[dict(x) for x in c.execute('SELECT * FROM teams ORDER BY name')]; news=[dict(x) for x in c.execute('SELECT n.* FROM news n JOIN teams t ON t.id=n.team_id ORDER BY COALESCE(published,found) DESC LIMIT 2500')]
            with lock: status=json.loads(json.dumps(state))
            self.send_json({'teams':teams,'news':news,'state':status,'interval':INTERVAL,'brand':brand,'boot':BOOT,'server_time':time.time()}); return
        self.send_json({'error':'Não encontrado'},404)
    def do_POST(self):
        # All mutations require the server-side secret; read endpoints remain public.
        if not ADMIN_KEY or not hmac.compare_digest(self.headers.get('X-Admin-Key','').encode(),ADMIN_KEY.encode()):
            return self.send_json({'error':'Acesso administrativo necessário.'},403)
        try:
            if self.headers.get_content_type()!='application/json': return self.send_json({'error':'JSON necessário'},415)
            length=int(self.headers.get('Content-Length','0'))
            if length<0 or length>(360000 if self.path=='/api/brand' else 12000): return self.send_json({'error':'Dados muito grandes'},413)
            data=json.loads(self.rfile.read(length) or b'{}')
            with db() as c:
                if self.path=='/api/brand':
                    title=str(data.get('title','')).strip()
                    if not 1<=len(title)<=70: raise ValueError('Nome deve ter de 1 a 70 caracteres.')
                    icon=data.get('icon','TS')
                    if icon not in ICONS: raise ValueError('Selecione um ícone válido.')
                    current=get_brand(c)
                    custom=checked_icon(data['custom']) if 'custom' in data else current['custom']
                    c.execute("INSERT INTO settings(key,value) VALUES ('brand',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(json.dumps({'title':title,'icon':icon,'custom':custom},ensure_ascii=False),))
                elif self.path=='/api/team':
                    name=str(data.get('name','')).strip()[:100]; query=str(data.get('query','')).strip()[:250]
                    if not name: raise ValueError('Informe o nome da equipe.')
                    query=query or '"'+name.replace('"','')+'" futebol'
                    if c.execute('SELECT COUNT(*) FROM teams').fetchone()[0]>=30: raise ValueError('Limite de 30 equipes.')
                    c.execute('INSERT INTO teams(name,query,competitions) VALUES (?,?,?)',(name,query,competition_labels(data.get('competitions'))))
                elif self.path=='/api/team_competitions':
                    tid=int(data['id']); changed=c.execute('UPDATE teams SET competitions=? WHERE id=?',(competition_labels(data.get('competitions')),tid)).rowcount
                    if not changed: raise ValueError('Equipe não encontrada.')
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
