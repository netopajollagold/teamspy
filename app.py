import base64, binascii, hmac, json, sqlite3, threading, time, re, unicodedata, hashlib, urllib.request, urllib.parse, xml.etree.ElementTree as ET, webbrowser, os
import socket, ipaddress, http.client, html as html_lib
import io
from PIL import Image, UnidentifiedImageError
import urllib.error
import instagram_monitor as ig
import storage
import bid_monitor as bid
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
social_priority={}
social_retry={}
social_pause=0
SOCIAL_STEP=30
APP_VERSION='18.1'
bid_run_lock=threading.Lock()
bid_last_attempt=0.0
bid_enabled=os.environ.get('TEAMSPY_BID_ENABLED','1').strip()!='0'
bid_state={'enabled':bid_enabled,'ok':None,'message':'Aguardando primeira consulta ao BID oficial' if bid_enabled else 'Coleta automática desativada','last':None,'count':0,'interval':bid.INTERVAL}
press_attempt={}
press_status={}
PRESS_EVERY=3 # One of every three slots; share the existing Meta rate budget.
social_next_request=0
social_turn=0
CATALOG=json.loads((ROOT/'catalogo.json').read_text(encoding='utf-8'))
priority={}
last_attempt={}
BATCH=14
PANEL_INTERVAL=50
# 01/12/2026 00:00 no horário de Brasília = 03:00 UTC.
CUTOFF="2026-12-01T03:00:00+00:00"
CUTOFF_DT=datetime.fromisoformat(CUTOFF)
def in_history(value):
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
        return dt.tzinfo is not None and dt>=CUTOFF_DT
    except (AttributeError,TypeError,ValueError):
        return False
PRIORITY_TTL=180
BACKGROUND_BATCH=2
background_next=0
maintenance_next=0
DEFAULT_BRAND={'title':'TEAMSPY · RADAR FUTEBOL','icon':'TS','custom':''}
ICONS={'TS','⚽','🎯','📡','📊','🏆','🛡️','🦅'}
MAX_ICON=250*1024

def db():
    return storage.connection(DB)

def init():
    if not storage.REMOTE: DB.parent.mkdir(parents=True,exist_ok=True)
    storage.prepare()
    with db() as c:
        if storage.REMOTE: c.execute("SELECT pg_advisory_xact_lock(15915001)")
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
        if 'instagram' not in {r[1] for r in c.execute('PRAGMA table_info(teams)')}:
            c.execute("ALTER TABLE teams ADD COLUMN instagram TEXT NOT NULL DEFAULT ''")
        for column,definition in [('channel',"TEXT NOT NULL DEFAULT 'news'"),('caption',"TEXT NOT NULL DEFAULT ''"),('media_type',"TEXT NOT NULL DEFAULT ''"),('gallery',"TEXT NOT NULL DEFAULT '[]'"),('instagram_user',"TEXT NOT NULL DEFAULT ''")]:
            if column not in {r[1] for r in c.execute('PRAGMA table_info(news)')}: c.execute(f'ALTER TABLE news ADD COLUMN {column} {definition}')
        if 'relevance_ok' not in {r[1] for r in c.execute('PRAGMA table_info(news)')}:
            c.execute('ALTER TABLE news ADD COLUMN relevance_ok INTEGER NOT NULL DEFAULT 1')
        storage.migrate_local(c,DB)
        if not c.execute("SELECT 1 FROM meta WHERE key='initialized'").fetchone():
            c.execute('INSERT INTO teams(name,query) VALUES (?,?)',('Volta Redonda','"Volta Redonda" futebol OR "Voltaço"'))
            c.execute("INSERT INTO meta VALUES ('initialized')")

        seed_catalog(c)
        if not c.execute("SELECT 1 FROM meta WHERE key='instagram_v7'").fetchone():
            c.executemany("UPDATE teams SET instagram=? WHERE catalog_key=? AND instagram=''",[(v,k) for k,v in ig.SEED.items()])
            c.execute("INSERT INTO meta VALUES ('instagram_v7')")
        if not c.execute("SELECT 1 FROM meta WHERE key='instagram_carioca_v12'").fetchone():
            c.executemany("UPDATE teams SET instagram=? WHERE catalog_key=? AND instagram=''",[(v,k) for k,v in ig.CARIOCA_SEED.items()])
            c.execute("INSERT INTO meta VALUES ('instagram_carioca_v12')")
        apply_catalog_v13(c)
        migrate_independente(c)
        for row in c.execute("SELECT key,value FROM settings WHERE key LIKE ?",('press_status:%',)):
            handle=row['key'].split(':',1)[1]
            if handle not in ig.PRESS_HANDLES: continue
            try:
                saved=json.loads(row['value']); press_attempt[handle]=float(saved['attempt']); press_status[handle]=saved['result']
            except (KeyError,ValueError,TypeError): pass
        c.execute('CREATE INDEX IF NOT EXISTS news_channel_date ON news(channel,published)')
        c.execute('CREATE INDEX IF NOT EXISTS news_ig_source_url ON news(instagram_user,url)')
        if 'relevance_ok' not in {r[1] for r in c.execute('PRAGMA table_info(news)')}:
            c.execute('ALTER TABLE news ADD COLUMN relevance_ok INTEGER NOT NULL DEFAULT 1')
        if not c.execute("SELECT 1 FROM meta WHERE key='relevance_v10'").fetchone():
            clubs={t['id']:dict(t) for t in c.execute("SELECT * FROM teams WHERE kind='club'")}
            rejected=[(n['id'],) for n in c.execute("SELECT id,team_id,title FROM news WHERE channel='news'") if n['team_id'] in clubs and not team_matches(clubs[n['team_id']],n['title'])]
            c.executemany('UPDATE news SET relevance_ok=0 WHERE id=?',rejected)
            c.execute("INSERT INTO meta VALUES ('relevance_v10')")
            print('Filtro V10: '+str(len(rejected))+' notícias anteriores ocultadas por falta de vínculo claro com o clube.',flush=True)

def norm(s): return ''.join(x for x in unicodedata.normalize('NFKD',s.lower()) if not unicodedata.combining(x))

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

def apply_catalog_v13(c):
    if c.execute("SELECT 1 FROM meta WHERE key='catalog_v13_2027'").fetchone(): return
    new=set(CATALOG.get('v13_new_keys',[]))
    for t in CATALOG['teams']:
        k=t['key']
        row=c.execute('SELECT * FROM teams WHERE catalog_key=? OR name=?',(k,t['name'])).fetchone()
        if row is None and k in new:
            c.execute('INSERT INTO teams(name,query,competitions,catalog_key,kind,uf,logo,aliases) VALUES (?,?,?,?,?,?,?,?)',(t['name'],t['query'],', '.join(t['competitions']),k,t.get('kind','club'),t['uf'],t['logo'],json.dumps(t['aliases'],ensure_ascii=False)))
        elif row:
            if not row['catalog_key'] and k in new:
                c.execute('UPDATE teams SET catalog_key=?,uf=?,aliases=? WHERE id=?',(k,t['uf'],json.dumps(t['aliases'],ensure_ascii=False),row['id']))
            extra=CATALOG.get('v13_competitions',{}).get(k,[])
            if extra:
                merged=', '.join(dict.fromkeys([x.strip() for x in row['competitions'].split(',') if x.strip()]+extra))
                c.execute('UPDATE teams SET competitions=? WHERE id=?',(merged,row['id']))
            if k=='SP:oeste' and row['name']=='Oeste' and not c.execute('SELECT 1 FROM teams WHERE name=?',(t['name'],)).fetchone():
                c.execute('UPDATE teams SET name=?,aliases=? WHERE id=?',(t['name'],json.dumps(t['aliases'],ensure_ascii=False),row['id']))
                if row['query']=='("Oeste") futebol': c.execute('UPDATE teams SET query=? WHERE id=?',(t['query'],row['id']))
    for k,handle in CATALOG.get('v13_instagram',{}).items():
        if not c.execute("SELECT 1 FROM teams WHERE lower(instagram)=? AND catalog_key<>?",(handle,k)).fetchone():
            c.execute("UPDATE teams SET instagram=? WHERE catalog_key=? AND kind='club' AND instagram=''",(handle,k))
    c.execute("INSERT INTO meta VALUES ('catalog_v13_2027')")

# V16.5: distinguish homonymous clubs and migrate the user-confirmed article only.
LIMEIRA_KEY='SP:independente de limeira'
LIMEIRA_HEADLINE='lateral esquerdo e o 11o reforco do independente'
def limeira_confirmed(title,source):
    return key_name(title or '')==LIMEIRA_HEADLINE and key_name(source or '')=='rapido no ar'

def migrate_independente(c):
    if c.execute("SELECT 1 FROM meta WHERE key='independente_v165'").fetchone(): return
    t=next(x for x in CATALOG['teams'] if x['key']==LIMEIRA_KEY)
    row=c.execute('SELECT id FROM teams WHERE catalog_key=?',(LIMEIRA_KEY,)).fetchone()
    if not row:
        row=c.execute("SELECT id FROM teams WHERE name=? AND (uf=? OR uf='')",(t['name'],'SP')).fetchone()
        if row:
            c.execute("UPDATE teams SET catalog_key=?,uf=?,aliases=?,logo=CASE WHEN logo_manual=1 OR logo<>'' THEN logo ELSE ? END WHERE id=?",(LIMEIRA_KEY,'SP',json.dumps(t['aliases'],ensure_ascii=False),t['logo'],row['id']))
        else:
            c.execute('INSERT INTO teams(name,query,competitions,catalog_key,kind,uf,logo,aliases) VALUES (?,?,?,?,?,?,?,?)',(t['name'],t['query'],', '.join(t['competitions']),LIMEIRA_KEY,'club','SP',t['logo'],json.dumps(t['aliases'],ensure_ascii=False)))
    dest=c.execute('SELECT id FROM teams WHERE catalog_key=?',(LIMEIRA_KEY,)).fetchone()['id']
    for n in c.execute("SELECT n.id,n.title,n.source FROM news n JOIN teams t ON t.id=n.team_id WHERE n.channel='news' AND t.catalog_key='AP:independente'").fetchall():
        if limeira_confirmed(n['title'],n['source']): c.execute('UPDATE news SET team_id=?,relevance_ok=1 WHERE id=?',(dest,n['id']))
    c.execute("INSERT INTO meta VALUES ('independente_v165')")

# Club identity, not a substring match. Ambiguous names are intentionally conservative.
EXPLICIT={
 'RJ:americano':['Americano FC','Americano Futebol Clube','Americano de Campos','Americano de Campos dos Goytacazes','Americano RJ','Americano campista'],
 'RJ:volta redonda':['Volta Redonda FC','Volta Redonda Futebol Clube','Voltaço'],
 'RJ:madureira':['Madureira EC','Madureira Esporte Clube','Madureira RJ'],
 'RJ:bangu':['Bangu AC','Bangu Atlético Clube','Bangu RJ'],
 'RJ:boavista':['Boavista SC','Boavista Sport Club','Boavista RJ','Boavista de Saquarema'],
 'RJ:nova iguacu':['Nova Iguaçu FC','Nova Iguaçu Futebol Clube','Nova Iguaçu RJ'],
 'SP:sao paulo':['São Paulo FC','São Paulo Futebol Clube','SPFC','Tricolor Paulista'],
 'SP:santos':['Santos FC','Santos Futebol Clube','Peixe'],
 'RJ:flamengo':['CR Flamengo','Clube de Regatas do Flamengo','Flamengo RJ','Mengão'],
 'RJ:fluminense':['Fluminense FC','Fluminense Football Club','Fluminense RJ'],
 'RJ:botafogo':['Botafogo RJ','Botafogo de Futebol e Regatas','Glorioso'],
 'RJ:vasco da gama':['Vasco da Gama','CR Vasco da Gama','Vasco SAF','Vasco RJ'],
 'BA:vitoria':['EC Vitória','Esporte Clube Vitória','Vitória da Bahia','Vitória BA'],
 'BA:bahia':['EC Bahia','Esporte Clube Bahia','Bahia BA'],
 'CE:fortaleza':['Fortaleza EC','Fortaleza Esporte Clube'],
 'CE:ceara':['Ceará SC','Ceará Sporting Club'],
}
# These bare names also denote places, ordinary words or different sports.
AMBIGUOUS=set(key_name(x) for x in "Americano|Volta Redonda|Nova Iguaçu|Madureira|Bangu|Boavista|São Paulo|Santos|Bahia|Ceará|Fortaleza|Amazonas|Manaus|Goiás|Paraná|Maranhão|Piauí|Sergipe|Rio Branco|São Francisco|Vitória|Floresta|Ferroviário|Maracanã|Horizonte|Gama|Serra|Imperatriz|Athletic|Betim|Costa Rica|Ação|Bragantino|Sousa|Treze|Decisão|Altos|River|Globo|GAS|ASA|Avenida|Glória|Confiança|Lagarto|Falcon|União|Nacional|Capital|Porto|Barcelona|Primavera|Independente|Independência|Trem|Oratório|Real|América|Atlético|Juventude|Operário|Santa Cruz|Cruzeiro|Botafogo|Fluminense|Flamengo|Vasco|Flu|Peixe|Glorioso|Tricolor".split('|'))
SHORT_BY_KEY={t['key']:key_name(t['short']) for t in CATALOG['teams'] if t.get('kind')!='competition'}
COLLISIONS={a:{k for k,v in SHORT_BY_KEY.items() if v==a} for a in set(SHORT_BY_KEY.values())}
# Nationally used unqualified names, allowed only in a football-specific subject context.
PRIMARY={'RJ:flamengo','RJ:fluminense','RJ:botafogo','RJ:vasco da gama','SP:santos','BA:vitoria','MG:cruzeiro','RS:juventude','PE:nautico','PE:santa cruz'}
ACTION=r'(?:vence|venceu|perde|perdeu|empata|empatou|enfrenta|enfrentara|recebe|visita|anuncia|anunciou|contrata|contratou|renova|renovou|dispensa|demite|apresenta|oficializa|lanca|estreia|estreara|treina|treinou|acerta|define|divulga|confirma|disputa|avanca|elimina|classifica|se classifica|se prepara|se reapresenta|fecha|busca|reforca|inicia|conquista|marca|goleia|sofre|tem|mira|volta|vai|joga|jogara|segue|e eliminado|e campeao|e derrotado|x|vs|contra)\b'
FOOTBALL=re.compile(r'\b(?:futebol|clube|time|equipe|elenco|jogador(?:es)?|atleta(?:s)?|treinador|tecnico|goleiro|zagueiro|atacante|volante|lateral|meia|reforco(?:s)?|contratacao|contratacoes|pre temporada|treino(?:s)?|campeonato|carioca|brasileirao|libertadores|sul americana|serie [abcd]|copa do brasil|rodada|estadio|partida|gol|gols|placar|torcida|classificacao|saf|escala(?:cao|coes)|uniforme(?:s)?|patrocinador|patrocinio|relacionados)\b')
NON_FOOTBALL=re.compile(r'\b(?:futebol americano|nfl|super bowl|flag football|rugby|basquete|nba|volei|futsal|beisebol|hockey|hoquei)\b')

def aliases_for(t):
    try: aliases=json.loads(t.get('aliases') or '[]')
    except (TypeError,ValueError): aliases=[]
    return list(dict.fromkeys([t['name']]+aliases+EXPLICIT.get(t.get('catalog_key',''),[])))

def team_matches(t,title):
    if t.get('kind')=='competition': return True
    text=key_name(html_lib.unescape(title or '')); key=t.get('catalog_key',''); uf=key_name(t.get('uf',''))
    base=SHORT_BY_KEY.get(key,key_name(t['name']))
    if not text or NON_FOOTBALL.search(text): return False
    if key=='AP:independente':
        return bool(re.search(r'\bindependente\b',text) and re.search(r'\b(?:amapaense|amapa|santana|macapa)\b',text) and not re.search(r'\blimeira\b',text))
    if key==LIMEIRA_KEY:
        return bool(re.search(r'\bindependente\b',text) and re.search(r'\blimeira\b',text) and not re.search(r'\b(?:amapaense|amapa)\b',text))
    if key=='RJ:americano':
        if any(re.search(r'\b'+re.escape(key_name(a))+r'\b',text) for a in EXPLICIT[key]): return True
        if not re.search(r'\b(?:carioca|campista|campos dos goytacazes|ferj|serie a2 do rio)\b',text): return False
    aliases=sorted({key_name(a) for a in aliases_for(t) if key_name(a)},key=len,reverse=True)
    for a in aliases:
        if not re.search(r'(?<!\w)'+re.escape(a)+r'(?!\w)',text): continue
        # Ignore explicit qualifiers for another state/club even if bare name appears.
        if a==base or a in AMBIGUOUS or len(a)<=3:
            tail=re.findall(r'\b'+re.escape(a)+r' ([a-z]{2})(?:\b)',text)
            states={'ac','al','ap','am','ba','ce','df','es','go','ma','mt','ms','mg','pa','pb','pr','pe','pi','rj','rn','rs','ro','rr','sc','sp','se','to'}
            if any(x in states-{'se'} and x!=uf for x in tail): continue
            if len(COLLISIONS.get(a,()))>1 and key not in PRIMARY: continue
            # Reject bare name when embedded in another catalogued club name.
            other_aliases=[n for k,n in SHORT_BY_KEY.items() if k!=key and n!=a and (' '+a+' ') in (' '+n+' ')]
            if any(re.search(r'\b'+re.escape(n)+r'\b',text) for n in other_aliases): continue
            # A location mention is not a club mention (e.g. "gol em Volta Redonda").
            if re.search(r'\b(?:em|na cidade de|no municipio de) '+re.escape(a)+r'\b',text) and not re.search(r'\b'+re.escape(a)+r' '+ACTION,text): continue
            direct=re.search(r'(?<!\w)'+re.escape(a)+r' '+ACTION,text)
            role=re.search(r'\b(?:elenco|time|clube|equipe|jogadores?|tecnico|treinador|torcida|goleiro|atacante|zagueiro|volante|reforcos?|contratacoes|diretoria|presidente|treino|pre temporada|uniforme|saf) (?:d[oa]s?|para o|para a) '+re.escape(a)+r'\b',text)
            match=re.search(r'\b(?:x|vs|contra) (?:o |a )?'+re.escape(a)+r'\b',text)
            if (direct or role or match) and (a not in AMBIGUOUS or FOOTBALL.search(text) or key.startswith('RJ:') and a in {'americano','flamengo','vasco da gama','fluminense','bangu','boavista','madureira','volta redonda'} or a in {'botafogo','vasco','santos','sao paulo'} and bool(match)):
                return True
            # Acronyms and distinctive names can match in a clear football headline;
            # names of locations/common words cannot pass via generic context alone.
            if a not in AMBIGUOUS and len(COLLISIONS.get(a,()))<=1 and FOOTBALL.search(text) and not re.search(r'\b(?:em|na cidade de|no municipio de) '+re.escape(a)+r'\b',text): return True
            continue
        if a in {'peixe','flu','glorioso','tricolor'}: continue
        # Qualified alias or distinctive full name; a place-only mention is rejected.
        if re.search(r'\b(?:em|na cidade de|no municipio de) '+re.escape(a)+r'\b',text) and not re.search(r'\b'+re.escape(a)+r' '+ACTION,text): continue
        if a in {key_name(t['name']),base} and not FOOTBALL.search(text) and not re.search(r'\b'+re.escape(a)+r' '+ACTION,text): continue
        return True
    return False

def club_query(t):
    key=t.get('catalog_key','')
    if key=='AP:independente': return '"Independente" (Amapá OR Amapaense OR Santana OR Macapá) futebol -Limeira'
    if key=='RJ:americano': return '("Americano FC" OR "Americano Futebol Clube" OR "Americano de Campos" OR "Americano campista" OR ("Americano" "Carioca")) -"futebol americano" -NFL'
    if key=='RJ:volta redonda': return '("Volta Redonda FC" OR "Volta Redonda Futebol Clube" OR "Voltaço" OR ("Volta Redonda" futebol)) -"futebol americano"'
    return t['query']+' -"futebol americano" -NFL' if t.get('kind')=='club' else t['query']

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

def category(title):
    t=norm(title)
    for name,words in [('Lesões e desfalques',['lesao','lesion','desfalque','machuc','departamento medico','suspens','fora do jogo']),('Mercado',['contrat','reforco','mercado','negocia','transfer','renova','emprestimo','sondagem','rescisao']),('Escalação e treino',['escalac','escalado','treino','treinamento','provavel time','preparacao','coletivo']),('Comissão técnica',['treinador','tecnico','comissao tecnica','demit','auxiliar']),('Jogos e resultados',['vence','venceu','derrota','empate','placar','confronto','rodada','estreia','jogo','partida','classifica'])]:
        if any(w in t for w in words): return name
    return 'Geral'

def now(): return datetime.now(timezone.utc).isoformat()
def feed_url(query): return 'https://news.google.com/rss/search?'+urllib.parse.urlencode({'q':'('+query+') after:2026-11-30','hl':'pt-BR','gl':'BR','ceid':'BR:pt-419'})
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
        if not in_history(published): continue
        # Stable per team and publisher/title even when Google changes the redirect.
        ident=hashlib.sha256(f'{tid}|{norm(source)}|{norm(title)}'.encode()).hexdigest()
        result.append((ident,tid,title,source,url,published,now(),category(title),item_image(item),item.find('source').get('url','') if item.find('source') is not None else ''))
    return result

def store_rows(c,rows):
    rows=[r for r in rows if in_history(r[5])]
    if not rows: return 0
    # DB-API rowcount works for both sqlite3 and psycopg executemany.
    # total_changes is specific to sqlite3 and breaks PostgreSQL RSS ingestion.
    cursor=c.executemany('INSERT OR IGNORE INTO news(id,team_id,title,source,url,published,found,category,image,source_home) VALUES (?,?,?,?,?,?,?,?,?,?)',rows)
    added=max(0,cursor.rowcount)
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
            updates=[(images[norm(r['title'])],r['id']) for r in c.execute("SELECT id,title,source FROM news WHERE image='' AND julianday(published)>=julianday(?) ORDER BY found DESC LIMIT 2500",(CUTOFF,)) if norm(r['title']) in images and (norm(r['source']) in ('ge','ge.globo','ge.globo.com','globo esporte','globoesporte.com') or norm(r['source']).startswith('ge -'))]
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

# V16.9: bounded source download, decoded raster validation and compact PNG storage.
OGOL_PAGE_HOSTS={'www.ogol.com.br','ogol.com.br'}
OGOL_IMAGE_HOSTS=OGOL_PAGE_HOSTS|{'cdn-img.staticzz.com','staticzz.com','www.zerozero.pt','zerozero.pt'}
CREST_MAX=250*1024
CREST_DOWNLOAD_MAX=5*1024*1024
CREST_PIXEL_MAX=8_000_000
crest_decode_slots=threading.BoundedSemaphore(2)
crest_previews={}
crest_preview_lock=threading.Lock()

def ogol_page(value):
    u=urllib.parse.urlsplit(str(value).strip())
    m=re.fullmatch(r'/equipe/[a-zA-Z0-9_-]+/(\d{1,9})/?',u.path)
    if u.scheme!='https' or u.hostname not in OGOL_PAGE_HOSTS or u.username or u.password or u.port not in (None,443) or not m:
        raise ValueError('Cole o link HTTPS da página de uma equipe no oGol (ex.: /equipe/nome/1234).')
    return 'https://www.ogol.com.br'+u.path.rstrip('/'),m[1]

def ogol_fetch(url,hosts,limit,accept):
    for _ in range(4):
        url=public_url(url); u=urllib.parse.urlsplit(url)
        if u.hostname not in hosts: raise ValueError('O endereço redirecionou para uma fonte não autorizada.')
        conn=PublicHTTPS(u.hostname,timeout=8)
        try:
            conn.request('GET',urllib.parse.urlunsplit(('', '', u.path or '/',u.query,'')),headers={'User-Agent':'TEAMSPY/16.9 (club crest preview)','Accept':accept,'Accept-Language':'pt-BR','Accept-Encoding':'identity'})
            r=conn.getresponse()
            if r.status in (301,302,303,307,308):
                loc=r.getheader('Location')
                if not loc: raise ValueError('Redirecionamento sem destino.')
                url=urllib.parse.urljoin(url,loc); continue
            if r.status!=200: raise ValueError('A fonte recusou ou não disponibilizou o arquivo (HTTP '+str(r.status)+').')
            raw=r.read(limit+1)
            if len(raw)>limit:
                if limit==CREST_DOWNLOAD_MAX: raise ValueError('Imagem da fonte acima de 5 MB. Escolha uma versão menor do escudo.')
                raise ValueError('Página da fonte acima do limite permitido. Tente o link direto da imagem.')
            return url,(r.getheader('Content-Type') or '').split(';')[0].lower().strip(),raw
        finally: conn.close()
    raise ValueError('Muitos redirecionamentos.')

class OgolCrestParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True); self.images=[]; self.title=''; self.in_title=False
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='title': self.in_title=True
        if tag=='meta' and (a.get('property') or a.get('name') or '').lower() in ('og:image','og:image:secure_url','twitter:image'):
            self.images.append((0,a.get('content','')))
        if tag=='img':
            for k in ('src','data-src','data-original','data-lazy-src'):
                if a.get(k): self.images.append((1,a[k]))
            for k in ('srcset','data-srcset'):
                for v in (a.get(k) or '').split(','):
                    if v.strip(): self.images.append((2,v.strip().split()[0]))
    def handle_endtag(self,tag):
        if tag=='title': self.in_title=False
    def handle_data(self,data):
        if self.in_title: self.title+=data

def ogol_candidates(page,club_id,markup):
    parser=OgolCrestParser(); parser.feed(markup)
    out=[]
    for rank,src in sorted(parser.images,key=lambda x:x[0]):
        url=urllib.parse.urljoin(page,src); u=urllib.parse.urlsplit(url)
        if u.scheme!='https' or u.hostname not in OGOL_IMAGE_HOSTS or u.username or u.password or u.port not in (None,443): continue
        # Never select the opposing team, site brand, player photograph, or ad.
        if not re.search(r'/logos/(?:equipas|equipes|teams)/',u.path,re.I): continue
        if not re.search(r'(?:^|/)'+re.escape(club_id)+r'(?:[_\-.]|/)',u.path): continue
        if url not in out: out.append(url)
    return parser.title.strip()[:180],out[:4]

def crest_mime(raw):
    if raw.startswith(b'\x89PNG\r\n\x1a\n'): return 'image/png'
    if raw.startswith(b'\xff\xd8\xff'): return 'image/jpeg'
    if raw[:4]==b'RIFF' and raw[8:12]==b'WEBP': return 'image/webp'
    return ''

def ogol_direct_image(value):
    # Direct URLs must point to a club crest, not an arbitrary image or page.
    url=str(value).strip()
    u=urllib.parse.urlsplit(url)
    if len(url)>1000 or u.scheme!='https' or u.hostname not in OGOL_IMAGE_HOSTS or u.username or u.password or u.port not in (None,443):
        raise ValueError('Use um link HTTPS da página do clube ou da imagem do escudo no oGol/CDN autorizado.')
    m=re.fullmatch(r'/img/logos/(?:equipas|equipes|teams)/(?:[a-zA-Z0-9_-]+/)*(\d{1,9})(?:[_-][a-zA-Z0-9_.-]+)?\.(?:png|jpe?g|webp)',u.path,re.I)
    if not m:
        raise ValueError('Informe uma página de equipe do oGol ou um link direto do escudo (PNG, JPG ou WEBP).')
    return u._replace(fragment='').geturl(),m[1]

def optimize_crest(raw,mime):
    # Re-encode only verified raster pixels, never save untrusted metadata.
    # Limit dimensions before decoding and keep the existing database size budget.
    if not raw or len(raw)>CREST_DOWNLOAD_MAX:
        raise ValueError('Imagem da fonte acima de 5 MB.')
    formats={'image/png':'PNG','image/jpeg':'JPEG','image/webp':'WEBP'}
    expected=formats.get(mime)
    if not expected or crest_mime(raw)!=mime:
        raise ValueError('Formato de escudo inválido.')
    with crest_decode_slots:
        try:
            with Image.open(io.BytesIO(raw),formats=[expected]) as im:
                w,h=im.size
                if not (0<w<=4096 and 0<h<=4096 and w*h<=CREST_PIXEL_MAX):
                    raise ValueError('Imagem com resolução muito alta. Escolha uma versão menor do escudo.')
                im.verify()
            with Image.open(io.BytesIO(raw),formats=[expected]) as im:
                im.seek(0)
                im.load()
                # RGBA retains the original transparent background. Do not stretch or upscale.
                im=im.convert('RGBA')
                for side in (512,384,256,192,128):
                    scaled=im.copy() if max(im.size)<=side else im.resize(tuple(max(1,round(d*side/max(im.size))) for d in im.size),Image.Resampling.LANCZOS)
                    # Create a new pixel-only image to avoid propagating metadata.
                    clean=Image.new('RGBA',scaled.size)
                    clean.paste(scaled)
                    with io.BytesIO() as buf:
                        clean.save(buf,format='PNG',optimize=True)
                        out=buf.getvalue()
                    if len(out)<=CREST_MAX: return 'image/png',out
            raise ValueError('Não foi possível compactar o escudo.')
        except (UnidentifiedImageError,OSError,Image.DecompressionBombError,SyntaxError) as exc:
            raise ValueError('A fonte não retornou uma imagem válida ou está corrompida.') from exc


def crest_record(page,title,url,mime,raw):
    mime,raw=optimize_crest(raw,mime)
    return {'page':page,'title':title,'source':url,'mime':mime,'data':base64.b64encode(raw).decode('ascii'),'hash':hashlib.sha256(raw).hexdigest()[:24]}

def fetch_ogol_crest(value):
    value=str(value).strip()
    if len(value)>1000: raise ValueError('Link muito longo.')
    if not urllib.parse.urlsplit(value).path.startswith('/equipe/'):
        direct,club_id=ogol_direct_image(value)
        final,typ,raw=ogol_fetch(direct,OGOL_IMAGE_HOSTS,CREST_DOWNLOAD_MAX,'image/png,image/jpeg,image/webp')
        if ogol_direct_image(final)[1]!=club_id: raise ValueError('A imagem redirecionou para outro clube.')
        mime=crest_mime(raw)
        if not mime or typ!=mime: raise ValueError('O link não retornou uma imagem PNG, JPG ou WEBP válida.')
        return crest_record('', 'Escudo por link direto · ID oGol '+club_id, final,mime,raw)
    page,club_id=ogol_page(value)
    final,typ,raw=ogol_fetch(page,OGOL_PAGE_HOSTS,2_000_000,'text/html')
    if typ not in ('text/html','application/xhtml+xml') or ogol_page(final)[1]!=club_id: raise ValueError('A página retornada não corresponde ao clube informado.')
    title,candidates=ogol_candidates(final,club_id,raw.decode('utf-8','replace'))
    for candidate in candidates:
        try:
            url,typ,raw=ogol_fetch(candidate,OGOL_IMAGE_HOSTS,CREST_DOWNLOAD_MAX,'image/png,image/jpeg,image/webp')
            # Redirects must still identify the same club, and the bytes must be raster image data.
            _,verified=ogol_candidates(final,club_id,'<img src="'+html_lib.escape(url,quote=True)+'">')
            mime=crest_mime(raw)
            if verified and mime and typ==mime:
                return crest_record(page,title,url,mime,raw)
        except (ValueError,OSError,http.client.HTTPException): continue
    raise ValueError('Não consegui obter um escudo identificável desta página. O oGol pode bloquear a consulta ou ter alterado o formato. Tente o link direto da imagem neste mesmo formulário.')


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
                row=c.execute("SELECT id,title,url,source_home,article_url FROM news WHERE channel='news' AND image='' AND relevance_ok=1 AND image_retry<=? AND julianday(published)>=julianday(?) ORDER BY julianday(published) DESC LIMIT 1",(time.time(),CUTOFF)).fetchone()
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
        req=urllib.request.Request(feed_url(club_query(team)),headers={'User-Agent':'Mozilla/5.0 (compatible; RadarFutebol/1.0)','Accept':'application/rss+xml, application/xml, text/xml'})
        with urllib.request.urlopen(req,timeout=18) as r: data=r.read(4_000_000)
        rows=[r for r in parse_feed(data,tid) if ig.football_only(r[2])]
        if team.get('kind')=='club':
            rows=[r for r in rows if team_matches(team,r[2]) or (team.get('catalog_key')==LIMEIRA_KEY and limeira_confirmed(r[2],r[3]))]
        with db() as c:
            if not c.execute('SELECT 1 FROM teams WHERE id=?',(tid,)).fetchone(): return tid,{'ok':True,'count':0,'new':0}
            new=store_rows(c,rows)
        return tid,{'ok':True,'count':len(rows),'new':new,'at':now()}
    except storage.StorageError:
        print('RSS: falha de armazenamento para equipe '+str(tid),flush=True)
        return tid,{'ok':False,'error':'RSS: banco de dados indisponível ou operação recusada','at':now()}
    except urllib.error.HTTPError as e:
        return tid,{'ok':False,'error':'RSS: HTTP '+str(e.code),'at':now()}
    except Exception as e:
        print('RSS: falha para equipe '+str(tid)+' ('+type(e).__name__+')',flush=True)
        return tid,{'ok':False,'error':'Falha na consulta RSS ('+type(e).__name__+')','at':now()}

def choose_batch(teams, ts):
    """Called under lock. Selected sources due now go first, oldest first."""
    for k in list(priority):
        if priority[k]<ts: priority.pop(k,None)
    ordered=sorted(teams,key=lambda t:(last_attempt.get(t['id'],0),t['id']))
    preferred=[t for t in ordered if t['id'] in priority and ts-last_attempt.get(t['id'],0)>=INTERVAL]
    background=[t for t in ordered if t['id'] not in priority and ts-last_attempt.get(t['id'],0)>=INTERVAL]
    batch=preferred[:BATCH]
    if ts>=background_next:
        # Reserve the selected scope its full capacity; background still gets a small turn.
        batch+=background[:BACKGROUND_BATCH if priority else BATCH]
    return batch

def refresh():
    global background_next, maintenance_next
    try:
        with db() as c: teams=[dict(x) for x in c.execute('SELECT * FROM teams')]
        with lock:
            ts=time.time(); batch=choose_batch(teams,ts)
            if ts>=background_next: background_next=ts+INTERVAL
            for t in batch: last_attempt[t['id']]=ts
            state['active_batch']=[t['id'] for t in batch]
        if not batch: return
        # Collect independently. A slow source must not discard results from other clubs.
        from concurrent.futures import as_completed
        results={}
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures=[pool.submit(fetch,t) for t in batch]
            for f in as_completed(futures):
                tid,result=f.result(); results[tid]=result
                with lock:
                    state['status'][tid]=result
                    last_attempt[tid]=time.time()
        if time.time()>=maintenance_next:
            maintenance_next=time.time()+900
            # Histórico fixo desde 01/12/2026; não excluir por idade de coleta.
            # Do not hold the priority collector while the extra GE image feed is fetched.
            threading.Thread(target=ge_enrich,daemon=True).start()
        with lock: state['batch_status']=results; state['last']=now(); state['error']=None
    except Exception as e:
        with lock: state['error']=str(e); background_next=max(background_next,time.time()+30)
    finally:
        with lock:
            ts=time.time()
            state['next']=max(ts,min([background_next or ts]+[last_attempt.get(k,0)+INTERVAL for k,v in priority.items() if v>ts]))
            state['active_batch']=[]; state['running']=False

def start_refresh():
    with lock:
        if state['running']: return False
        state['running']=True; state['started']=time.time()
    threading.Thread(target=refresh,daemon=True).start(); return True

def loop():
    # Give the initial browser request a chance to register its selection on cold start.
    time.sleep(3)
    while True:
        with lock:
            ts=time.time()
            due=not state['running'] and (ts>=background_next or any(exp>ts and ts-last_attempt.get(k,0)>=INTERVAL for k,exp in priority.items()))
        if due: start_refresh()
        time.sleep(2)

def store_social(c,rows):
    for r in rows:
        c.execute("""INSERT INTO news(id,team_id,title,source,url,published,found,category,image,caption,media_type,gallery,instagram_user,channel) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'instagram') ON CONFLICT(id) DO UPDATE SET title=excluded.title,caption=excluded.caption,category=excluded.category,image=CASE WHEN excluded.image<>'' THEN excluded.image ELSE news.image END,gallery=CASE WHEN excluded.gallery<>'[]' THEN excluded.gallery ELSE news.gallery END,media_type=excluded.media_type,relevance_ok=1""",r)

# Restrict media-source attribution to clubs explicitly identified in the caption.
# A newsroom's identity is never sufficient to assign a post to a club.
def press_matches(clubs, caption):
    if ig.blocked_caption(caption): return []
    text=key_name(html_lib.unescape(caption)); mentions=set(re.findall(r'(?<![\w@])@([a-zA-Z0-9_.]{1,30})',caption.lower()))
    # Exact official handles only, uniquely linked in the existing catalog.
    handles={}
    for t in clubs:
        if t.get('instagram'): handles.setdefault(t['instagram'].lower(),[]).append(t['id'])
    explicit={ids[0] for h,ids in handles.items() if len(ids)==1 and h in mentions}
    hits=[]
    for t in clubs:
        if t['id'] in explicit or team_matches(t,text): hits.append(t)
    return hits

def press_rows(items,clubs,handle):
    rows=[]; accepted=0
    for post in items:
        if not isinstance(post,dict): continue
        caption=str(post.get('caption') or '')
        if not caption or ig.blocked_caption(caption): continue
        matched=press_matches(clubs,caption)
        count=0
        for t in matched:
            mapped=dict(t,instagram=handle)
            rr=ig.normalize_posts([post],mapped,category)
            rows.extend(rr); count+=len(rr)
        if count: accepted+=1
    return rows,accepted

def poll_press(handle,stamp):
    global social_pause
    result={'ok':False,'error':'Falha temporária','at':now(),'user':handle}
    try:
        items=ig.fetch_press(handle)
        with db() as c:
            clubs=[dict(t) for t in c.execute("SELECT id,name,instagram,kind,uf,catalog_key,aliases FROM teams WHERE kind='club'")]
            rows,accepted=press_rows(items,clubs,handle)
            # Re-evaluate recent posts from this source: edited or now unrelated captions
            # must not keep stale team assignments. Preserve rows and seen state.
            mids={str(p.get('id','')) for p in items if isinstance(p,dict) and re.fullmatch(r'\d{1,40}',str(p.get('id','')))}
            # Existing post IDs are team-scoped; update only actual source rows via permalink.
            links={ig.https_url(p.get('permalink'),True) for p in items if isinstance(p,dict) and str(p.get('id','')) in mids}; links.discard('')
            if links:
                c.executemany("UPDATE news SET relevance_ok=0 WHERE channel='instagram' AND instagram_user=? AND url=?",[(handle,u) for u in links])
            store_social(c,rows)
        result={'ok':True,'count':accepted,'received':len(items),'blocked':len(items)-accepted,'associations':len(rows),'at':now(),'user':handle}
    except ig.MetaError as e:
        result={'ok':False,'error':e.label(),'code':e.code,'http':e.http,'subcode':e.subcode,'at':now(),'user':handle}
        if e.code in (4,17,32,613,80004) or e.http==429: social_pause=time.time()+3600
        elif e.code==190 or e.http==401: social_pause=time.time()+900
    except Exception as e:
        result={'ok':False,'error':'Falha local ao salvar publicações ('+type(e).__name__+')','at':now(),'user':handle}
    try:
        with db() as c:
            c.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('press_status:'+handle,json.dumps({'attempt':stamp,'result':result},ensure_ascii=False)))
    except Exception: pass
    message='Imprensa @'+handle+': '+(str(result['count'])+' publicações associadas' if result['ok'] else result['error'])
    print(message,flush=True)
    with lock:
        press_status[handle]=result; social_state['running']=False; social_state['last']=now(); social_state['next']=max(social_next_request,social_pause); social_state['message']=message

def social_once():
    global social_pause,social_next_request,social_turn
    if not ig.ready():
        with lock: social_state['message']=ig.config_status()
        return
    with db() as c: teams=[dict(t) for t in c.execute("SELECT id,name,instagram FROM teams WHERE kind='club' AND instagram<>''")]
    stamp=time.time(); press=None; team=None
    with lock:
        if social_state['running'] or stamp<max(social_pause,social_next_request): return
        for k in list(social_priority):
            if social_priority[k]<stamp: social_priority.pop(k,None)
        ordered=sorted((t for t in teams if stamp>=social_retry.get(t['id'],0) and stamp-social_attempt.get(t['id'],0)>=ig.INTERVAL),key=lambda t:(social_attempt.get(t['id'],0),t['id']))
        press_due=sorted((h for h in ig.PRESS_HANDLES if ig.PRESS_ENABLED and stamp-press_attempt.get(h,0)>=ig.INTERVAL),key=lambda h:press_attempt.get(h,0))
        if press_due and (not ordered or social_turn%PRESS_EVERY==PRESS_EVERY-1):
            press=press_due[0]; press_attempt[press]=stamp; handle=press
        elif ordered:
            explicit=[t for t in ordered if social_priority.get(t['id'],0)>stamp]
            preferred=explicit or [t for t in ordered if priority.get(t['id'],0)>stamp]
            pool=preferred or ordered
            team=next((t for t in pool if t['instagram']=='flamengo' and t['id'] not in social_attempt),pool[0])
            social_attempt[team['id']]=stamp; handle=team['instagram']
        else: return
        social_turn+=1; social_next_request=stamp+SOCIAL_STEP
        social_state['running']=True; social_state['message']='Consultando @'+handle
    if press:
        poll_press(press,stamp); return
    result={'ok':False,'error':'Falha ao processar publicações','at':now(),'user':team['instagram']}; message=result['error']
    try:
        items=ig.fetch_profile(team['instagram'])
        rows=[r for r in ig.normalize_posts(items,team,category) if in_history(r[5])]
        blocked_ids=[(ig.post_key(team['id'],p['id']),) for p in items if isinstance(p,dict) and re.fullmatch(r'\d{1,40}',str(p.get('id',''))) and ig.blocked_caption(p.get('caption'))]
        with db() as c:
            current=c.execute('SELECT instagram FROM teams WHERE id=?',(team['id'],)).fetchone()
            if current and current[0]==team['instagram']:
                c.executemany("UPDATE news SET relevance_ok=0 WHERE channel='instagram' AND id=?",blocked_ids)
                store_social(c,rows)
        result={'ok':True,'count':len(rows),'received':len(items),'blocked':len(blocked_ids),'at':now(),'user':team['instagram']}
        message='@'+team['instagram']+': '+str(len(rows))+' publicações válidas de '+str(len(items))+' recebidas · '+str(len(blocked_ids))+' bloqueadas por conteúdo/palavras-chave'
    except ig.MetaError as e:
        result={'ok':False,'error':e.label(),'code':e.code,'http':e.http,'subcode':e.subcode,'at':now(),'user':team['instagram']}; message=e.label()
        if e.code in (4,17,32,613,80004) or e.http==429: social_pause=time.time()+3600
        elif e.code==190 or e.http==401: social_pause=time.time()+900
        else:
            # One inaccessible profile must not stop Flamengo or other valid profiles.
            with lock: social_retry[team['id']]=time.time()+300
    except Exception as e:
        message='Falha local ao salvar publicações ('+type(e).__name__+')'
        result={'ok':False,'error':message,'at':now(),'user':team['instagram']}
        with lock: social_retry[team['id']]=time.time()+120
    finally:
        print('Instagram @'+team['instagram']+': '+message,flush=True)
        with lock:
            social_state['running']=False; social_state['last']=now(); social_state['next']=max(social_next_request,social_pause); social_state['message']=message; social_state['status'][team['id']]=result

def social_loop():
    time.sleep(3)
    print('Instagram: '+ig.config_status(),flush=True)
    while True:
        try:
            if ig.ready(): social_once()
        except Exception:
            with lock: social_state['message']='Falha temporária na coleta Instagram'; social_state['running']=False
        time.sleep(2)

def bid_once():
    global bid_last_attempt
    if not bid_run_lock.acquire(blocking=False): return False
    try:
        # Share the cooldown between scheduled and administrator requests.
        if time.monotonic()-bid_last_attempt<60 and bid_last_attempt: return False
        bid_last_attempt=time.monotonic()
        with lock: bid_state.update(running=True)
        stage='consulta'
        try:
            records=bid.fetch()
            stage='armazenamento'
            with db() as c:
                teams=[dict(t) for t in c.execute("SELECT * FROM teams WHERE kind='club'")]
                rows,stats=bid.make_rows(records,teams)
                added=bid.store(c,rows)
            with lock: bid_state.update(ok=True,last=now(),count=added,stats=stats,code='ok',detail='',message='Consulta da tabela pública concluída; cobertura limitada aos registros retornados.')
        except Exception as e:
            code=e.code if isinstance(e,bid.BIDError) else ('banco' if stage=='armazenamento' else 'falha_consulta')
            detail=str(e)[:220] if isinstance(e,bid.BIDError) else ('Falha ao processar ou armazenar registros.' if stage=='armazenamento' else 'Falha de consulta: '+type(e).__name__)
            with lock: bid_state.update(ok=False,last=now(),code=code,message='BID indisponível. Importação manual disponível.',detail=detail)
            print('BID CBF: '+code+' — '+detail,flush=True)
        finally:
            with lock: bid_state.update(running=False)
        return True
    finally: bid_run_lock.release()

def bid_loop():
    time.sleep(12)
    while bid_enabled:
        bid_once(); time.sleep(bid.INTERVAL)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def send_json(self,data,code=200):
        raw=json.dumps(data,ensure_ascii=False).encode(); self.send_response(code); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        try: return self._get()
        except storage.StorageError: return self.send_json({'error':'Banco indisponível. Tente novamente.'},503)
    def _get(self):
        path=urllib.parse.urlsplit(self.path).path
        if path in ('/tv/','/admin/','/health/'):
            path=path.rstrip('/')
        if path in ('/','/tv','/admin'):
            raw=(ROOT/('tv.html' if path=='/tv' else 'index.html')).read_bytes(); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Cache-Control','no-cache'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
        if path=='/health':
            try:
                with db() as c: c.execute('SELECT 1').fetchone()
                return self.send_json({'ok':True,'storage':'postgresql' if storage.REMOTE else 'sqlite'})
            except Exception: return self.send_json({'ok':False,'error':'Banco indisponível'},503)
        if path=='/api/team-crest':
            q=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            tid=q.get('id',[''])[0]; version=q.get('v',[''])[0]
            if not re.fullmatch(r'\d{1,12}',tid) or not re.fullmatch(r'[0-9a-f]{24}',version): return self.send_json({'error':'Escudo não encontrado'},404)
            with db() as c:
                row=c.execute('SELECT value FROM settings WHERE key=?',('crest:'+tid,)).fetchone()
                team=c.execute("SELECT logo FROM teams WHERE id=? AND kind='club'",(int(tid),)).fetchone()
            if not row or not team: return self.send_json({'error':'Escudo não encontrado'},404)
            record=json.loads(row[0]); expected='/api/team-crest?id='+tid+'&v='+version
            if record['hash']!=version or team[0]!=expected: return self.send_json({'error':'Escudo não encontrado'},404)
            raw=base64.b64decode(record['data']); self.send_response(200); self.send_header('Content-Type',record['mime']); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Cache-Control','public, max-age=86400'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
        if path=='/api/brand-icon':
            with db() as c: value=get_brand(c)['custom']
            if not value: return self.send_json({'error':'Sem imagem personalizada'},404)
            head,encoded=value.split(',',1); raw=base64.b64decode(encoded); self.send_response(200); self.send_header('Content-Type',head[5:].split(';')[0]); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Cache-Control','no-cache'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
        if path=='/api/bid_status':
            with lock: snapshot=dict(bid_state)
            return self.send_json(snapshot)
        if path=='/api/data':
            with db() as c:
                brand=public_brand(get_brand(c)); teams=[dict(x) for x in c.execute('SELECT * FROM teams ORDER BY kind,name')]
                q=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                comp=q.get('competition',[''])[0]; raw_ids=q.get('ids',[''])[0]; channel=q.get('channel',[''])[0]; channel=channel if channel in ('news','instagram','bid') else ''
                ids={int(x) for x in raw_ids.split(',')[:900] if x.isdigit() and len(x)<12}
                scope=[t for t in teams if (not comp or comp in [x.strip() for x in t['competitions'].split(',')]) and (not ids or t['id'] in ids)]
                if comp or ids:
                    with lock:
                        for t in scope:
                            if t['kind']=='club' or not any(x['kind']=='club' for x in scope): priority[t['id']]=time.time()+PRIORITY_TTL
                            if channel=='instagram' and t['kind']=='club' and t['instagram']: social_priority[t['id']]=time.time()+PRIORITY_TTL
                chosen=[t['id'] for t in scope if not (t['kind']=='competition' and any(x['kind']=='club' for x in scope))]
                news=[]
                if chosen:
                    args=chosen+[CUTOFF]+([channel] if channel else [])
                    # Return the full collected history of this scope, strictly by publication date.
                    sql="SELECT * FROM news WHERE team_id IN ("+','.join('?' for _ in chosen)+") AND relevance_ok=1 AND julianday(published)>=julianday(?)"+(' AND channel=?' if channel else '')+" ORDER BY julianday(published) DESC,id ASC"
                    news=[dict(x) for x in c.execute(sql,args)]
                    news=[n for n in news if (n['channel']=='bid' or (not ig.blocked_caption(n['caption']) if n['channel']=='instagram' else ig.football_only(n['title'])))]
                club_logos=[t for t in teams if t['kind']=='club']
                lookup={t['id']:t for t in teams}
                # For a generic tournament story use a crest only on a unique club match.
                for n in news:
                    t=lookup[n['team_id']]
                    if n['channel']=='news' and t['kind']=='club' and t['catalog_key'] and not team_matches(t,n['title']) and not (t['catalog_key']==LIMEIRA_KEY and limeira_confirmed(n['title'],n['source'])): n['crest_suppress']=True
                    if t['kind']=='competition':
                        hits=[club for club in club_logos if comp in club['competitions'].split(', ') and team_matches(club,n['title'])] if comp else []
                        if len(hits)==1 and hits[0]['logo']: n['crest']=hits[0]['logo']; n['crest_name']=hits[0]['name']
            with lock: status=json.loads(json.dumps(state)); social=json.loads(json.dumps(social_state)); press_snapshot=json.loads(json.dumps(press_status))
            social.update({"configured":ig.ready(),"configuration":ig.config_status(),"profiles":sum(bool(t["instagram"]) for t in teams),"interval":ig.INTERVAL,"request_step":SOCIAL_STEP,"paused_until":social_pause,"scope_profiles":sum(bool(t["instagram"]) for t in scope if t["kind"]=="club"),"scope_posts":sum(n["channel"]=="instagram" for n in news)})
            social['press']={'enabled':ig.PRESS_ENABLED,'profiles':list(ig.PRESS_HANDLES),'status':press_snapshot,'scope_posts':sum(n['channel']=='instagram' and n['instagram_user'] in ig.PRESS_HANDLES for n in news)}
            for t in teams:
                t['instagram_suggestion']=CATALOG.get('v13_candidates',{}).get(t['catalog_key'],'') if not t['instagram'] else ''
            self.send_json({'teams':teams,'news':news,'state':status,'interval':INTERVAL,'brand':brand,'boot':BOOT,'server_time':time.time(),'competitions':CATALOG['competitions'],'season':CATALOG['season'],'batch':BATCH,'panel_interval':PANEL_INTERVAL,'history_start':CUTOFF,'scope_ids':chosen,'scope_channel':channel,'instagram':social,'bid':dict(bid_state),'version':APP_VERSION,'storage':'postgresql' if storage.REMOTE else 'sqlite'}); return
        self.send_json({'error':'Não encontrado'},404)
    def do_POST(self):
        # All mutations require the server-side secret; read endpoints remain public.
        if not ADMIN_KEY or not hmac.compare_digest(self.headers.get('X-Admin-Key','').encode(),ADMIN_KEY.encode()):
            return self.send_json({'error':'Acesso administrativo necessário.'},403)
        try:
            if self.headers.get_content_type()!='application/json': return self.send_json({'error':'JSON necessário'},415)
            length=int(self.headers.get('Content-Length','0'))
            if length<0 or length>(360000 if self.path=='/api/brand' else 100000 if self.path in ('/api/instagram_bulk','/api/bid_import') else 12000): return self.send_json({'error':'Dados muito grandes'},413)
            data=json.loads(self.rfile.read(length) or b'{}')
            if self.path=='/api/bid_retry':
                if not bid_enabled: return self.send_json({'error':'Coleta automática desativada.'},409)
                if not bid_once(): return self.send_json({'error':'Consulta em andamento ou realizada há menos de 60 segundos.'},429)
                with lock: snapshot=dict(bid_state)
                return self.send_json(snapshot)
            if self.path=='/api/bid_import':
                if data.get('confirmed') is not True: raise ValueError('Confirme a conferência com o BID oficial.')
                records=bid.parse_csv(str(data.get('text','')))
                with db() as c:
                    teams=[dict(t) for t in c.execute("SELECT * FROM teams WHERE kind='club'")]
                    rows,stats=bid.make_rows(records,teams,manual=True)
                    added=bid.store(c,rows)
                return self.send_json({'ok':True,'added':added,**stats})
            if self.path=='/api/ogol_crest_preview':
                tid=int(data['id'])
                with db() as c: team=c.execute("SELECT name FROM teams WHERE id=? AND kind='club'",(tid,)).fetchone()
                if not team: raise ValueError('Clube não encontrado.')
                try: record=fetch_ogol_crest(data.get('url',''))
                except (OSError,http.client.HTTPException): raise ValueError('Não foi possível conectar à fonte do escudo. Tente novamente.') from None
                token=os.urandom(24).hex()
                with crest_preview_lock:
                    for k,v in list(crest_previews.items()):
                        if v[0]<time.time(): crest_previews.pop(k,None)
                    while len(crest_previews)>=16: crest_previews.pop(next(iter(crest_previews)))
                    crest_previews[token]=(time.time()+600,tid,record)
                return self.send_json({'ok':True,'token':token,'title':record['title'],'source':record['source'],'preview':'data:'+record['mime']+';base64,'+record['data']})
            result={'ok':True}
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
                        c.execute("DELETE FROM news WHERE team_id=? AND channel='instagram' AND instagram_user=?",(tid,current[0]))
                        c.execute('UPDATE teams SET instagram=? WHERE id=?',(handle,tid))
                        with lock: social_attempt.pop(tid,None); social_retry.pop(tid,None); social_priority.pop(tid,None); social_state['status'].pop(tid,None)
                elif self.path=='/api/instagram_bulk':
                    profiles=data.get('profiles')
                    if not isinstance(profiles,list) or not 1<=len(profiles)<=850: raise ValueError('Informe de 1 a 850 perfis.')
                    added=0; skipped=[]
                    for item in profiles:
                        if not isinstance(item,dict): raise ValueError('Formato inválido.')
                        k=str(item.get('key','')).strip(); handle=ig.username(item.get('instagram',''))
                        if not k or not handle: raise ValueError('Informe chave e perfil em cada linha.')
                        row=c.execute("SELECT id,instagram FROM teams WHERE catalog_key=? AND kind='club'",(k,)).fetchone()
                        if not row: skipped.append(k+': clube não encontrado'); continue
                        if row['instagram']: skipped.append(k+': já cadastrado'); continue
                        if c.execute('SELECT 1 FROM teams WHERE lower(instagram)=?',(handle,)).fetchone(): skipped.append(k+': perfil já vinculado a outro clube'); continue
                        c.execute('UPDATE teams SET instagram=? WHERE id=?',(handle,row['id'])); added+=1
                    result.update(added=added,skipped=skipped)
                elif self.path=='/api/ogol_crest_save':
                    tid=int(data['id']); token=str(data.get('token',''))
                    with crest_preview_lock: pending=crest_previews.get(token)
                    if not pending or pending[0]<time.time() or pending[1]!=tid: raise ValueError('Prévia expirada ou clube alterado. Busque novamente.')
                    record=pending[2]; logo='/api/team-crest?id='+str(tid)+'&v='+record['hash']
                    if not c.execute("UPDATE teams SET logo=?,logo_manual=1 WHERE id=? AND kind='club'",(logo,tid)).rowcount: raise ValueError('Clube não encontrado.')
                    c.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('crest:'+str(tid),json.dumps(record,ensure_ascii=False)))
                    result.update(logo=logo)
                elif self.path=='/api/team_logo':
                    tid=int(data['id']); logo=str(data.get('logo','')).strip()
                    parsed=urllib.parse.urlsplit(logo)
                    if logo and (len(logo)>1000 or parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password): raise ValueError('Use uma URL HTTPS pública de imagem.')
                    if not c.execute("UPDATE teams SET logo=?,logo_manual=? WHERE id=? AND kind='club'",(logo,1 if logo else 0,tid)).rowcount: raise ValueError('Clube não encontrado.')
                    c.execute('DELETE FROM settings WHERE key=?',('crest:'+str(tid),))
                elif self.path=='/api/delete':
                    tid=int(data['id']); c.execute('DELETE FROM settings WHERE key=?',('crest:'+str(tid),)); c.execute('DELETE FROM news WHERE team_id=?',(tid,)); c.execute('DELETE FROM teams WHERE id=?',(tid,))
                    with lock: priority.pop(tid,None); last_attempt.pop(tid,None); state['status'].pop(tid,None); social_attempt.pop(tid,None); social_retry.pop(tid,None); social_priority.pop(tid,None); social_state['status'].pop(tid,None)
                elif self.path=='/api/seen': c.execute('UPDATE news SET seen=1 WHERE id=?',(str(data['id']),))
                elif self.path=='/api/seen_all': c.execute('UPDATE news SET seen=1')
                elif self.path!='/api/refresh': return self.send_json({'error':'Não encontrado'},404)
            if self.path in ('/api/team','/api/refresh'):
                if not start_refresh() and self.path=='/api/team':
                    # Next regular cycle will include the new team.
                    pass
            self.send_json(result)
        except storage.StorageError: self.send_json({'error':'Banco indisponível. Alteração não confirmada; tente novamente.'},503)
        except sqlite3.IntegrityError: self.send_json({'error':'Esta equipe já está cadastrada.'},400)
        except Exception as e: self.send_json({'error':str(e)},400)

if __name__=='__main__':
    if os.environ.get('RENDER')=='true' and not storage.REMOTE:
        raise SystemExit('Configure TEAMSPY_DATABASE_URL no Render antes de publicar a V15.')
    init(); print('Armazenamento: '+('PostgreSQL externo' if storage.REMOTE else 'SQLite local'),flush=True); server=ThreadingHTTPServer((HOST,PORT),Handler); threading.Thread(target=loop,daemon=True).start(); threading.Thread(target=image_loop,daemon=True).start(); threading.Thread(target=logo_loop,daemon=True).start(); threading.Thread(target=social_loop,daemon=True).start(); threading.Thread(target=bid_loop,daemon=True).start()
    print(f'RADAR FUTEBOL | porta {PORT}',flush=True)
    if HOST=='127.0.0.1' and os.environ.get('RADAR_OPEN_BROWSER')=='1': threading.Timer(0.8,lambda:webbrowser.open(f'http://127.0.0.1:{PORT}')).start()
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()
