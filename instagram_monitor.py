"""Read-only Meta Business Discovery integration. No scraping or credentials in browser."""
import os, re, json, time, hashlib, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone

TOKEN=os.getenv('META_ACCESS_TOKEN','').strip()
IG_ID=os.getenv('META_IG_USER_ID','').strip()
VERSION=os.getenv('META_GRAPH_VERSION','').strip()
ENABLED=os.getenv('META_INSTAGRAM_ENABLED','0')=='1'
try: INTERVAL=max(120,min(3600,int(os.getenv('META_POLL_SECONDS','120'))))
except ValueError: INTERVAL=120
SEED={'RJ:volta redonda':'voltacofc','RJ:flamengo':'flamengo','RJ:fluminense':'fluminensefc','RJ:vasco da gama':'vascodagama','RJ:botafogo':'botafogo','SP:sao paulo':'saopaulofc','SP:corinthians':'corinthians','SP:palmeiras':'palmeiras','SP:santos':'santosfc'}

class MetaError(Exception):
    def __init__(self, code=0, http=0): self.code=code; self.http=http
    def label(self):
        if self.code==190 or self.http==401: return 'Token inválido ou expirado. Verifique o Render.'
        if self.code in (4,17,32,613,80004) or self.http==429: return 'Limite da Meta atingido. Pausa automática.'
        if self.code in (10,200,299) or self.http==403: return 'Permissões da Meta insuficientes.'
        if self.code==100: return 'Perfil, campos ou versão indisponíveis. Confira o @ e a configuração.'
        return 'Falha de comunicação com a Meta. Nova tentativa automática.'

def ready(): return ENABLED and bool(TOKEN and re.fullmatch(r'\d+',IG_ID) and re.fullmatch(r'v\d+\.\d+',VERSION))
def config_status(): return 'desativado' if not ENABLED else 'aguardando configuração' if not ready() else 'configurado'

def username(value):
    s=str(value or '').strip()
    if s.startswith('https://'):
        u=urllib.parse.urlsplit(s)
        if u.hostname not in ('instagram.com','www.instagram.com') or u.username or u.password: raise ValueError('Informe o @ ou link do perfil Instagram.')
        s=u.path.strip('/')
    s=s.lstrip('@').lower()
    if s and not re.fullmatch(r'[a-z0-9_.]{1,30}',s): raise ValueError('Nome de usuário Instagram inválido.')
    return s

def https_url(s,post=False):
    try:
        u=urllib.parse.urlsplit(s or '')
        if u.scheme!='https' or not u.hostname or u.username or u.password or len(s)>4000: return ''
        if post and (u.hostname not in ('instagram.com','www.instagram.com') or not re.match(r'^/(p|reel|tv)/[A-Za-z0-9_-]+/?$',u.path)): return ''
        if not post and not (u.hostname.endswith('.cdninstagram.com') or u.hostname.endswith('.fbcdn.net') or u.hostname in ('cdninstagram.com','fbcdn.net')): return ''
        if any(k.lower() in ('access_token','appsecret_proof') for k in urllib.parse.parse_qs(u.query)): return ''
        return urllib.parse.urlunsplit((u.scheme,u.netloc,u.path,'' if post else u.query,''))
    except (ValueError,TypeError): return ''

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def fetch_profile(handle):
    if not ready(): raise MetaError()
    handle=username(handle)
    fields='business_discovery.username('+handle+'){username,media.limit(20){id,caption,media_type,media_product_type,media_url,thumbnail_url,permalink,timestamp,children{media_type,media_url,thumbnail_url}}}'
    url='https://graph.facebook.com/'+VERSION+'/'+IG_ID+'?'+urllib.parse.urlencode({'fields':fields})
    req=urllib.request.Request(url,headers={'Authorization':'Bearer '+TOKEN,'Accept':'application/json','User-Agent':'TEAMSPY/7.0'})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=20) as r: raw=json.loads(r.read(3_000_000))
    except urllib.error.HTTPError as e:
        try: code=int(json.loads(e.read(100000)).get('error',{}).get('code',0))
        except Exception: code=0
        raise MetaError(code,e.code) from None
    except Exception: raise MetaError() from None
    if 'error' in raw: raise MetaError(raw['error'].get('code',0))
    p=raw.get('business_discovery') or {}
    if p.get('username','').lower()!=handle or not isinstance(p.get('media',{}).get('data'),list): raise MetaError(100)
    return p['media']['data']

def normalize_posts(items,team,category):
    out=[]
    for p in items:
        if not isinstance(p,dict): continue
        mid=str(p.get('id','')); link=https_url(p.get('permalink'),True)
        if not re.fullmatch(r'\d{1,40}',mid) or not link: continue
        try:
            published=datetime.fromisoformat(p['timestamp'].replace('Z','+00:00')).astimezone(timezone.utc).isoformat()
        except (ValueError,TypeError,KeyError): continue
        if time.time()-datetime.fromisoformat(published).timestamp()>14*86400: continue
        caption=str(p.get('caption') or '').strip()[:2200]
        kind=p.get('media_type',''); product=p.get('media_product_type','')
        label='Reel' if product=='REELS' else {'VIDEO':'Vídeo','CAROUSEL_ALBUM':'Carrossel','IMAGE':'Foto'}.get(kind,'Publicação')
        gallery=[]
        for m in ([p] if kind!='CAROUSEL_ALBUM' else (p.get('children') or {}).get('data',[])[:20]):
            typ=m.get('media_type'); url=https_url(m.get('media_url')); poster=https_url(m.get('thumbnail_url')) if typ=='VIDEO' else url
            if poster: gallery.append(poster)
        cover=(gallery[0] if gallery else https_url(p.get('thumbnail_url') if kind=='VIDEO' else p.get('media_url')))
        title=' '.join(caption.split())[:180] or label+' de '+team['name']
        if len(' '.join(caption.split()))>180: title+='…'
        out.append((hashlib.sha256(('ig:'+str(team['id'])+':'+mid).encode()).hexdigest(),team['id'],title,'Instagram @'+team['instagram'],link,published,datetime.now(timezone.utc).isoformat(),category(caption),cover,caption,label,json.dumps(gallery,ensure_ascii=False),team['instagram']))
    return out
