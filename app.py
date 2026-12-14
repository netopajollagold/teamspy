import base64, binascii, hmac, json, sqlite3, threading, time, re, unicodedata, hashlib, urllib.request, urllib.parse, xml.etree.ElementTree as ET, webbrowser, os
import socket, ipaddress, http.client, html as html_lib
import instagram_monitor as ig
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
social_state={"status":{},"last":None,"next":None,"running":False,"message":ig.config_status()}
social_attempt={}
social_pause=0
CATALOG=json.loads((ROOT/'catalogo.json').read_text(encoding='utf-8'))
priority={}
last_attempt={}
BATCH=12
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
        for column,definition in [('source_home',"TEXT NOT NULL DEFAULT ''"),('article_url',"TEXT NOT NULL DEFAULT ''"),('image_status',"TEXT NOT NULL DEFAULT ''"),('image_retry','REAL NOT NULL DEFAULT 0')]:
            if column not in {r[1] for r in c.execute('PRAGMA table_info(news)')}: c.execute(f'ALTER TABLE news ADD COLUMN {column} {definition}')
        for column,definition in [('catalog_key',"TEXT NOT NULL DEFAULT ''"),('kind',"TEXT NOT NULL DEFAULT 'club'"),('uf',"TEXT NOT NULL DEFAULT ''"),('logo',"TEXT NOT NULL DEFAULT ''"),('aliases',"TEXT NOT NULL DEFAULT '[]'"),('logo_manual','INTEGER NOT NULL DEFAULT 0')]:
            if column not in {r[1] for r in c.execute('PRAGMA table_info(teams)')}: c.execute(f'ALTER TABLE teams ADD COLUMN {column} {definition}')
        c.execute('CREATE INDEX IF NOT EXISTS news_team_date ON news(team_id,published)')
        # Seed only on the first initialization, not after user removes all teams.
        c.execute('CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY)')
        c.execute('CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        if not c.execute("SELECT 1 FROM meta WHERE key='initialized'").fetchone():
            c.execute('INSERT INTO teams(name,query) VALUES (?,?)',('Volta Redonda','"Volta Redonda" futebol OR "Voltaço"'))
            c.execute("INSERT INTO meta VALUES ('initialized')")

        seed_catalog(c)
        if 'instagram' not in {r[1] for r in c.execute('PRAGMA table_info(teams)')}:
            c.execute("ALTER TABLE teams ADD COLUMN instagram TEXT NOT NULL DEFAULT ''")
        for column,definition in [('channel',"TEXT NOT NULL DEFAULT 'news'"),('caption',"TEXT NOT NULL DEFAULT ''"),('media_type',"TEXT NOT NULL DEFAULT ''"),('gallery',"TEXT NOT NULL DEFAULT '[]'"),('instagram_user',"TEXT NOT NULL DEFAULT ''")]:
            if column not in {r[1] for r in c.execute('PRAGMA table_info(news)')}: c.execute(f'ALTER TABLE news ADD COLUMN {column} {definition}')
        if not c.execute("SELECT 1 FROM meta WHERE key='instagram_v7'").fetchone():
            c.executemany("UPDATE teams SET instagram=? WHERE catalog_key=? AND instagram=''",[(v,k) for k,v in ig.SEED.items()])
            c.execute("INSERT INTO meta VALUES ('instagram_v7')")
        c.execute('CREATE INDEX IF NOT EXISTS news_channel_date ON news(channel,published)')

def key_name(s): return re.sub(r'[^a-z0-9]+',' ',norm(s)).strip()

def seed_catalog(c):
    if c.execute("SELECT 1 FROM meta WHERE key='catalog_v6_2027'").fetchone(): return
    for t in CATALOG['teams']:
        row=c.execute('SELECT * FROM teams WHERE catalog_key=? OR name=?',(t['key'],t['name'])).fetchone()
        comps=', '.join(t['competitions'])
        aliases=json.dumps(t['aliases'],ensure_ascii=False)
        if row:
            merged=', '.join(dict.fromkeys(x.strip() for x in (comps+','+row['competitions']).split(',') if x.strip()))
            c.execute("UPDATE teams SET catalog_key=?,kind=?,uf=?,logo=CASE WHEN logo_manual=1 OR logo<>'' THEN logo ELSE ? END,aliases=?,competitions=? WHERE id=?",(t['key'],t.get('kind','club'),t['uf'],t['logo'],aliases,merged,row['id']))
        else:
            c.execute('INSERT INTO teams(name,query,competitions,catalog_key,kind,uf,logo,aliases) VALUES (?,?,?,?,?,?,?,?)',(t['name'],t['query'],comps,t['key'],t.get('kind','club'),t['uf'],t['logo'],aliases))
    c.execute("INSERT INTO meta VALUES ('catalog_v6_2027')")

def team_matches(t,title):
    words=' '+key_name(title)+' '
    aliases=json.loads(t.get('aliases') or '[]')
    return any(' '+key_name(a)+' ' in words for a in aliases if key_name(a))

def logo_loop():
    # Exact name/alias matches only; do not guess between homonyms.
    while True:
        try:
            with db() as c: teams=[dict(t) for t in c.execute("SELECT * FROM teams WHERE kind='club'")]
            matches={}
            for t in teams:
                for a in set([t['name']]+json.loads(t['aliases'])):
                    k=key_name(a)
                    if k: matches.setdefault(k,set()).add(t['id'])
            for league in ('bra.1','bra.2','bra.3','bra.4','bra.copa_do_brazil','bra.camp.carioca','bra.camp.paulista','bra.camp.mineiro','bra.camp.gaucho','bra.camp.baiano','bra.camp.pernambucano','bra.camp.cearense','bra.camp.paranaense','bra.camp.catarinense','bra.camp.goiano'):
                try:
                    url='https://site.api.espn.com/apis/site/v2/sports/soccer/'+league+'/teams?limit=500'
                    with urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0'}),timeout=10) as r: payload=json.loads(r.read(3_000_000))
                    changes=[]
                    for sport in payload.get('sports',[]):
                        for lg in sport.get('leagues',[]):
                            for item in lg.get('teams',[]):
                                t=item.get('team',{}); ids=set()
                                for n in (t.get('displayName',''),t.get('name',''),t.get('shortDisplayName','')):
                                    if n: ids.update(matches.get(key_name(n),set()))
                                logo=next((x.get('href','') for x in t.get('logos',[]) if x.get('href','').startswith('https://a.espncdn.com/')), '')
                                if len(ids)==1 and logo: changes.append((logo,next(iter(ids))))
                    with db() as c: c.executemany("UPDATE teams SET logo=? WHERE id=? AND logo='' AND logo_manual=0",changes)
                except Exception: pass
                time.sleep(1)
        except Exception: pass
        time.sleep(86400)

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
        result.append((ident,tid,title,source,url,published,now(),category(title),item_image(item),item.find('source').get('url','') if item.find('source') is not None else ''))
    return result

def store_rows(c,rows):
    before=c.total_changes
    c.executemany('INSERT OR IGNORE INTO news(id,team_id,title,source,url,published,found,category,image,source_home) VALUES (?,?,?,?,?,?,?,?,?,?)',rows)
    added=c.total_changes-before
    c.executemany("UPDATE news SET image=? WHERE id=? AND image=''",[(r[8],r[0]) for r in rows if r[8]])
    c.executemany("UPDATE news SET source_home=? WHERE id=? AND source_home=''",[(r[9],r[0]) for r in rows if r[9]])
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

# Image enrichment runs independently of RSS monitoring, one article at a time.
# The URL decoder uses Google's undocumented public link-resolution protocol;
# if the provider blocks it we back off rather than try to bypass restrictions.
class ImageBlocked(Exception): pass

class PublicHTTPS(http.client.HTTPSConnection):
    def connect(self):
        # Resolve once, reject internal/non-global addresses, connect to the checked IP.
        addresses=socket.getaddrinfo(self.host,443,type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            raise ValueError('Endereço não público')
        last=None
        for family,kind,proto,_,addr in addresses:
            sock=socket.socket(family,kind,proto); sock.settimeout(self.timeout)
            try:
                sock.connect(addr)
                self.sock=self._context.wrap_socket(sock,server_hostname=self.host)
                return
            except OSError as e:
                last=e; sock.close()
        raise last or OSError('Sem conexão')

def public_url(url):
    u=urllib.parse.urlsplit(url)
    if u.scheme=='http': u=u._replace(scheme='https')
    if u.scheme!='https' or not u.hostname or u.username or u.password or u.port not in (None,443) or len(url)>4096: raise ValueError('URL inválida')
    return u._replace(fragment='').geturl()

def page_request(url, body=None, headers=None, google_only=False):
    # Small bounded reads, HTTPS only, no credentials, check every redirect.
    url=public_url(url)
    for _ in range(4):
        u=urllib.parse.urlsplit(url)
        if google_only and u.hostname!='news.google.com': raise ImageBlocked('Google redirecionou para outra página')
        conn=PublicHTTPS(u.hostname,timeout=7)
        try:
            h={'User-Agent':'Teamspy/5.0 (news preview)','Accept':'text/html, application/json','Accept-Language':'pt-BR,pt;q=0.9'}
            h.update(headers or {})
            conn.request('POST' if body is not None else 'GET',urllib.parse.urlunsplit(('', '', u.path or '/',u.query,'')),body=body,headers=h)
            r=conn.getresponse()
            if r.status in (301,302,303,307,308):
                dest=r.getheader('Location')
                if not dest: raise ValueError('Redirecionamento sem destino')
                # Never forward RPC payload/headers to a publisher.
                if body is not None: raise ImageBlocked('RPC redirecionado')
                url=public_url(urllib.parse.urljoin(url,dest)); continue
            if r.status in (403,429,503): raise ImageBlocked('HTTP '+str(r.status))
            if r.status!=200: raise ValueError('HTTP '+str(r.status))
            typ=(r.getheader('Content-Type') or '').lower()
            if not any(x in typ for x in ('html','json','text/plain','javascript','xml')): raise ValueError('Conteúdo não textual')
            data=r.read(1_500_000).decode('utf-8','replace')
            return url,data
        finally: conn.close()
    raise ValueError('Muitos redirecionamentos')

class ArticleParser(HTMLParser):
    def __init__(self):
        super().__init__(); self.meta={}; self.scripts=[]; self.inside=False; self.buf=[]; self.signature=''; self.timestamp=''
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if a.get('data-n-a-sg') and a.get('data-n-a-ts'):
            self.signature=a['data-n-a-sg']; self.timestamp=a['data-n-a-ts']
        if tag=='meta':
            key=(a.get('property') or a.get('name') or a.get('itemprop') or '').lower()
            if key and a.get('content'): self.meta.setdefault(key,a['content'])
        if tag=='script' and (a.get('type') or '').lower()=='application/ld+json': self.inside=True; self.buf=[]
    def handle_data(self,data):
        if self.inside: self.buf.append(data)
    def handle_endtag(self,tag):
        if tag=='script' and self.inside:
            self.inside=False
            try: self.scripts.append(json.loads(''.join(self.buf)))
            except (ValueError,RecursionError): pass

def article_nodes(obj,depth=0):
    if depth>12: return
    if isinstance(obj,list):
        for i in obj: yield from article_nodes(i,depth+1)
    elif isinstance(obj,dict):
        kinds=obj.get('@type',[]); kinds=[kinds] if isinstance(kinds,str) else kinds
        if isinstance(kinds,list) and any(isinstance(k,str) and k.lower().endswith(('article','blogposting')) for k in kinds): yield obj
        for key in ('@graph','mainEntity','mainEntityOfPage'):
            if key in obj: yield from article_nodes(obj[key],depth+1)

def img_candidates(obj):
    if isinstance(obj,str): yield obj
    elif isinstance(obj,list):
        for i in obj: yield from img_candidates(i)
    elif isinstance(obj,dict):
        for k in ('contentUrl','url'):
            if isinstance(obj.get(k),str): yield obj[k]

def article_photo(html,url):
    p=ArticleParser(); p.feed(html)
    candidates=[p.meta.get(k,'') for k in ('og:image:secure_url','og:image','og:image:url','twitter:image','twitter:image:src','image')]
    for script in p.scripts:
        for node in article_nodes(script): candidates.extend(img_candidates(node.get('image')))
    for candidate in candidates:
        if not candidate: continue
        v=image_url(urllib.parse.urljoin(url,candidate))
        if not v and candidate.startswith('http://'): v=image_url('https://'+candidate[7:])
        if v: return v
    return ''

def rpc_result(raw):
    # Responses may be preceded by anti-XSSI marker or a length line.
    for line in raw.splitlines():
        if not line.lstrip().startswith('['): continue
        try: frames=json.loads(line)
        except ValueError: continue
        for frame in frames if isinstance(frames,list) else []:
            if isinstance(frame,list) and len(frame)>2 and frame[:2]==['wrb.fr','Fbv4je'] and isinstance(frame[2],str):
                item=json.loads(frame[2]);
                if isinstance(item,list) and len(item)>1 and item[0]=='garturlres': return public_url(item[1])
    raise ValueError('Google não retornou link original')

def resolve_google(url):
    u=urllib.parse.urlsplit(url)
    if u.hostname!='news.google.com': return public_url(url)
    token=u.path.rstrip('/').split('/')[-1]
    if not re.fullmatch(r'[A-Za-z0-9_-]{10,3000}',token): raise ValueError('Link Google inválido')
    # Legacy IDs sometimes contain an original URL in a protobuf field.
    try:
        raw=base64.urlsafe_b64decode(token+'='*(-len(token)%4))
        if raw.startswith(b'\x08\x13\x22'):
            n=0; pos=3; shift=0
            while pos<len(raw) and shift<28:
                b=raw[pos]; pos+=1; n|=(b&127)<<shift
                if b<128: break
                shift+=7
            decoded=raw[pos:pos+n].decode('utf-8')
            if decoded.startswith(('https://','http://')): return public_url(decoded)
    except (ValueError,UnicodeError): pass
    _,html=page_request('https://news.google.com/rss/articles/'+token+'?hl=pt-BR&gl=BR&ceid=BR:pt-419',google_only=True)
    p=ArticleParser(); p.feed(html)
    if not p.signature or not p.timestamp.isdigit(): raise ImageBlocked('Google não ofereceu metadados de resolução')
    context=[['X','X',['X','X'],None,None,1,1,'BR:pt-419',None,1,None,None,None,None,None,0,1],'X','X',1,[1,1,1],1,1,None,0,0,None,0]
    inner=json.dumps(['garturlreq',context,token,int(p.timestamp),p.signature])
    body=urllib.parse.urlencode({'f.req':json.dumps([[['Fbv4je',inner]]])}).encode()
    _,raw=page_request('https://news.google.com/_/DotsSplashUi/data/batchexecute',body,{'Content-Type':'application/x-www-form-urlencoded;charset=UTF-8','Origin':'https://news.google.com','Referer':'https://news.google.com/','X-Same-Domain':'1'},google_only=True)
    return rpc_result(raw)

def exact_title(s):
    return re.sub(r'[^a-z0-9]+',' ',norm(html_lib.unescape(s))).strip()

def publisher_search(row):
    # Optional public WordPress REST API. Strict headline match, no guessed images.
    if not row.get('source_home'): return ''
    u=urllib.parse.urlsplit(public_url(row['source_home']))
    if u.hostname=='news.google.com': return ''
    # Only use this fallback for known WordPress-oriented publishers.
    if not any(u.hostname==d or u.hostname.endswith('.'+d) for d in ('mantosdofutebol.com.br','futebolinterior.com.br')): return ''
    endpoint=urllib.parse.urlunsplit(('https',u.netloc,'/wp-json/wp/v2/search',urllib.parse.urlencode({'search':row['title'],'subtype':'post','per_page':5}),''))
    _,raw=page_request(endpoint)
    for item in json.loads(raw):
        if isinstance(item,dict) and exact_title(str(item.get('title','')))==exact_title(row['title']): return public_url(item['url'])
    return ''

image_google_pause=0

def enrich_one(row):
    global image_google_pause
    dest=row.get('article_url') or ''
    if not dest:
        try: dest=publisher_search(row)
        except Exception: pass
    if not dest:
        google=urllib.parse.urlsplit(row['url']).hostname=='news.google.com'
        if google and time.time()<image_google_pause: return '', '', 'deferred'
        try: dest=resolve_google(row['url'])
        except ImageBlocked:
            if google: image_google_pause=time.time()+1800
            return '', '', 'blocked'
        except Exception: return '', '', 'unavailable'
    try:
        final,html=page_request(dest)
        image=article_photo(html,final)
        return image,final,'ok' if image else 'unavailable'
    except ImageBlocked: return '',dest,'blocked'
    except Exception: return '',dest,'unavailable'

def image_loop():
    while True:
        try:
            with db() as c:
                # Rotate by oldest attempt; prioritize fresh stories with no attempt.
                row=c.execute("SELECT id,title,url,source_home,article_url FROM news WHERE channel='news' AND image='' AND image_retry<=? ORDER BY COALESCE(published,found) DESC LIMIT 1",(time.time(),)).fetchone()
            if not row: time.sleep(15); continue
            row=dict(row)
            image,article,result=enrich_one(row)
            retry=time.time()+(1800 if result in ('blocked','deferred') else 21600)
            with db() as c:
                if image:
                    c.execute("UPDATE news SET image=?,article_url=?,image_status='ok' WHERE url=? AND image=''",(image,article,row['url']))
                else:
                    c.execute("UPDATE news SET article_url=CASE WHEN ?<>'' THEN ? ELSE article_url END,image_status=?,image_retry=? WHERE url=? AND image=''",(article,article,result,retry,row['url']))
            time.sleep(5)
        except Exception as e:
            print('Imagens:',type(e).__name__,str(e)[:140],flush=True); time.sleep(30)


def fetch(team):
    tid=team['id']
    try:
        req=urllib.request.Request(feed_url(team['query']),headers={'User-Agent':'Mozilla/5.0 (compatible; RadarFutebol/1.0)','Accept':'application/rss+xml, application/xml, text/xml'})
        with urllib.request.urlopen(req,timeout=18) as r: data=r.read(4_000_000)
        rows=parse_feed(data,tid)
        if team.get('kind')=='club' and team.get('catalog_key'):
            rows=[r for r in rows if team_matches(team,r[2])]
        with db() as c:
            if not c.execute('SELECT 1 FROM teams WHERE id=?',(tid,)).fetchone(): return tid,{'ok':True,'count':0,'new':0}
            new=store_rows(c,rows)
        return tid,{'ok':True,'count':len(rows),'new':new,'at':now()}
    except Exception as e: return tid,{'ok':False,'error':str(e),'at':now()}

def refresh():
    try:
        with db() as c: teams=[dict(x) for x in c.execute('SELECT * FROM teams')]
        with lock:
            ts=time.time()
            for k in list(priority):
                if priority[k]<ts: priority.pop(k,None)
            ordered=sorted(teams,key=lambda t:(last_attempt.get(t['id'],0),t['id']))
            preferred=[t for t in ordered if t['id'] in priority]
            background=[t for t in ordered if t['id'] not in priority]
            batch=preferred[:8]+background[:BATCH-min(8,len(preferred))]
            used={t['id'] for t in batch}
            batch+=( [t for t in ordered if t['id'] not in used][:BATCH-len(batch)] )
            for t in batch: last_attempt[t['id']]=ts
        with ThreadPoolExecutor(max_workers=5) as pool: results=dict(pool.map(fetch,batch))
        with db() as c: c.execute('DELETE FROM news WHERE found < ?',(datetime.fromtimestamp(time.time()-14*86400,timezone.utc).isoformat(),))
        images=ge_enrich() if teams else {'ok':True,'count':0}
        with lock: state['images']=images; state['status'].update(results); state['batch_status']=results; state['last']=now(); state['next']=time.time()+INTERVAL; state['error']=None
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

def social_once():
    global social_pause
    if not ig.ready(): return
    with db() as c: teams=[dict(t) for t in c.execute("SELECT id,name,instagram FROM teams WHERE kind='club' AND instagram<>''")]
    if not teams:
        with lock: social_state['message']='Nenhum perfil cadastrado'
        return
    stamp=time.time()
    with lock:
        if stamp<social_pause: return
        # Oldest checked profile first; alternate priority and other profiles to avoid starvation.
        ordered=sorted(teams,key=lambda t:(social_attempt.get(t['id'],0),t['id']))
        preferred=[t for t in ordered if priority.get(t['id'],0)>stamp]
        use_priority=len(social_attempt)==0 or int(stamp/ig.INTERVAL)%2==0
        team=(preferred or ordered)[0] if use_priority else ordered[0]
        social_attempt[team['id']]=stamp; social_state['running']=True; social_state['message']='Consultando @'+team['instagram']
    try:
        rows=ig.normalize_posts(ig.fetch_profile(team['instagram']),team,category)
        with db() as c:
            current=c.execute('SELECT instagram FROM teams WHERE id=?',(team['id'],)).fetchone()
            if current and current[0]==team['instagram']:
                for r in rows:
                    c.execute("""INSERT INTO news(id,team_id,title,source,url,published,found,category,image,caption,media_type,gallery,instagram_user,channel) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'instagram') ON CONFLICT(id) DO UPDATE SET title=excluded.title,caption=excluded.caption,category=excluded.category,image=excluded.image,gallery=excluded.gallery,media_type=excluded.media_type""",r)
        result={'ok':True,'count':len(rows),'at':now(),'user':team['instagram']}
        message='Instagram: última consulta concluída'
    except ig.MetaError as e:
        result={'ok':False,'error':e.label(),'at':now(),'user':team['instagram']}; message=e.label()
        if e.code in (4,17,32,613,80004) or e.http==429: social_pause=time.time()+3600
        elif e.code in (190,10,200,299) or e.http in (401,403): social_pause=time.time()+900
    except Exception:
        result={'ok':False,'error':'Falha ao processar publicações','at':now(),'user':team['instagram']}; message=result['error']
    finally:
        with lock:
            social_state['running']=False; social_state['last']=now(); social_state['next']=max(time.time()+ig.INTERVAL,social_pause); social_state['message']=message; social_state['status'][team['id']]=result

def social_loop():
    while True:
        try:
            if ig.ready(): social_once()
        except Exception:
            with lock: social_state['message']='Falha temporária na coleta Instagram'; social_state['running']=False
        time.sleep(ig.INTERVAL)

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
        if urllib.parse.urlsplit(self.path).path=='/api/data':
            with db() as c:
                brand=public_brand(get_brand(c)); teams=[dict(x) for x in c.execute('SELECT * FROM teams ORDER BY kind,name')]
                q=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                comp=q.get('competition',[''])[0]; raw_ids=q.get('ids',[''])[0]; channel=q.get('channel',[''])[0]; channel=channel if channel in ('news','instagram') else ''
                ids={int(x) for x in raw_ids.split(',')[:900] if x.isdigit() and len(x)<12}
                scope=[t for t in teams if (not comp or comp in [x.strip() for x in t['competitions'].split(',')]) and (not ids or t['id'] in ids)]
                if comp or ids:
                    with lock:
                        for t in scope: priority[t['id']]=time.time()+45
                chosen=[t['id'] for t in scope]
                news=[dict(x) for x in c.execute('SELECT * FROM news WHERE team_id IN ('+','.join('?' for _ in chosen)+')'+(' AND channel=?' if channel else '')+' ORDER BY COALESCE(published,found) DESC LIMIT 700',chosen+([channel] if channel else []))] if chosen else []
                club_logos=[t for t in teams if t['kind']=='club']
                lookup={t['id']:t for t in teams}
                # For a generic tournament story use a crest only on a unique club match.
                for n in news:
                    t=lookup[n['team_id']]
                    if n['channel']!='instagram' and t['kind']=='club' and t['catalog_key'] and not team_matches(t,n['title']): n['crest_suppress']=True
                    if t['kind']=='competition':
                        hits=[club for club in club_logos if comp in club['competitions'].split(', ') and team_matches(club,n['title'])] if comp else []
                        if len(hits)==1 and hits[0]['logo']: n['crest']=hits[0]['logo']; n['crest_name']=hits[0]['name']
            with lock: status=json.loads(json.dumps(state)); social=json.loads(json.dumps(social_state))
            social.update({"configured":ig.ready(),"configuration":ig.config_status(),"profiles":sum(bool(t["instagram"]) for t in teams),"interval":ig.INTERVAL})
            self.send_json({'teams':teams,'news':news,'state':status,'interval':INTERVAL,'brand':brand,'boot':BOOT,'server_time':time.time(),'competitions':CATALOG['competitions'],'season':CATALOG['season'],'batch':BATCH,'instagram':social}); return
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
                    if c.execute('SELECT COUNT(*) FROM teams').fetchone()[0]>=850: raise ValueError('Limite de 850 fontes.')
                    c.execute('INSERT INTO teams(name,query,competitions) VALUES (?,?,?)',(name,query,competition_labels(data.get('competitions'))))
                elif self.path=='/api/team_competitions':
                    tid=int(data['id']); changed=c.execute('UPDATE teams SET competitions=? WHERE id=?',(competition_labels(data.get('competitions')),tid)).rowcount
                    if not changed: raise ValueError('Equipe não encontrada.')
                elif self.path=='/api/admin_check':
                    pass
                elif self.path=='/api/team_instagram':
                    tid=int(data['id']); handle=ig.username(data.get('instagram',''))
                    current=c.execute("SELECT instagram FROM teams WHERE id=? AND kind='club'",(tid,)).fetchone()
                    if not current: raise ValueError('Clube não encontrado.')
                    if current[0]!=handle:
                        c.execute("DELETE FROM news WHERE team_id=? AND channel='instagram'",(tid,))
                        c.execute('UPDATE teams SET instagram=? WHERE id=?',(handle,tid))
                        with lock: social_attempt.pop(tid,None); social_state['status'].pop(tid,None)
                elif self.path=='/api/team_logo':
                    tid=int(data['id']); logo=str(data.get('logo','')).strip()
                    parsed=urllib.parse.urlsplit(logo)
                    if logo and (len(logo)>1000 or parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password): raise ValueError('Use uma URL HTTPS pública de imagem.')
                    if not c.execute("UPDATE teams SET logo=?,logo_manual=? WHERE id=? AND kind='club'",(logo,1 if logo else 0,tid)).rowcount: raise ValueError('Clube não encontrado.')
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
    init(); server=ThreadingHTTPServer((HOST,PORT),Handler); threading.Thread(target=loop,daemon=True).start(); threading.Thread(target=image_loop,daemon=True).start(); threading.Thread(target=logo_loop,daemon=True).start(); threading.Thread(target=social_loop,daemon=True).start()
    print(f'RADAR FUTEBOL | porta {PORT}',flush=True)
    if HOST=='127.0.0.1' and os.environ.get('RADAR_OPEN_BROWSER')=='1': threading.Timer(0.8,lambda:webbrowser.open(f'http://127.0.0.1:{PORT}')).start()
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()
