"""Read-only Meta Business Discovery integration. No scraping or credentials in browser."""
import os, re, json, time, hashlib, unicodedata, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timezone

TOKEN=os.getenv('META_ACCESS_TOKEN','').strip()
IG_ID=os.getenv('META_IG_USER_ID','').strip()
VERSION=os.getenv('META_GRAPH_VERSION','').strip()
ENABLED=os.getenv('META_INSTAGRAM_ENABLED','0').strip().lower() in ('1','true','yes','on')
try: INTERVAL=max(120,min(3600,int(os.getenv('META_POLL_SECONDS','120'))))
except ValueError: INTERVAL=120
SEED={'RJ:volta redonda':'voltacofc','RJ:flamengo':'flamengo','RJ:fluminense':'fluminensefc','RJ:vasco da gama':'vascodagama','RJ:botafogo':'botafogo','SP:sao paulo':'saopaulofc','SP:corinthians':'corinthians','SP:palmeiras':'palmeiras','SP:santos':'santosfc'}

# V12: seven additional Carioca 2027 club accounts, plus the five existing ones.
CARIOCA_SEED={
    'RJ:americano':'americano_futebolclube', 'RJ:bangu':'banguoficial',
    'RJ:boavista':'boavistasc', 'RJ:botafogo':'botafogo',
    'RJ:flamengo':'flamengo', 'RJ:fluminense':'fluminensefc',
    'RJ:madureira':'madureiraec', 'RJ:nova iguacu':'oficialnifc',
    'RJ:portuguesa':'portuguesarioofc', 'RJ:sampaio correa':'sampaiocorrearj',
    'RJ:vasco da gama':'vascodagama', 'RJ:volta redonda':'voltacofc',
}
SEED.update(CARIOCA_SEED)
# Only Instagram captions; word boundaries avoid matching unrelated substrings.
# "masculino" alone is deliberately not excluded (professional men's football).
BLOCKED_TERMS=('modelo masculino','modelos masculino','modelos masculinos','modelo masculinos',
    'feminino','feminina','femininos','femininas','infantil','infantis',
    'loja','lojas','shop','shops','compre','comprem','comprar',
    'mlksdexerem','promoção','promoções','samba','sambas')
def caption_key(value):
    text=unicodedata.normalize('NFKD',str(value or '').casefold())
    text=''.join(c for c in text if not unicodedata.combining(c))
    return re.sub(r'[^a-z0-9]+',' ',text).strip()
BLOCKED_PATTERN=re.compile(r'(?<![a-z0-9])(?:'+ '|'.join(re.escape(caption_key(t)) for t in BLOCKED_TERMS)+r')(?![a-z0-9])')
# V14: conservative field-football filter for both channels. Reject explicit
# non-football sport even when a club also mentions football in the same item.
OTHER_SPORT=re.compile(r'\b(?:futebol americano|futebol de areia|beach soccer|flag football|nfl|super bowl|rugby|basquete|basquetebol|nba|nbb|flabasquete|basketball|volei|voleibol|volleyball|superliga|futsal|beisebol|baseball|hockey|hoquei|handebol|handball|natacao|nadador(?:a|es|as)?|polo aquatico|remo|remador(?:a|es|as)?|remadores|regata(?:s)?|canoagem|canoista(?:s)?|iatismo|vela olimpica|atletismo|maratona|triatlo|ciclismo|ginastica|jud[oô]|jiu jitsu|karate|taekwondo|boxe|mma|ufc|esgrima|tenis|tenis de mesa|badminton|surf|surfe|skate|hipismo|golfe|e sports|esports|esporte(?:s)? olimpico(?:s)?|modalidade(?:s)? olimpica(?:s)?|jogos olimpicos|paralimpiadas|olimpiadas)\b')
# Generic words such as "atleta", "vitória", "treinamento", and "campeão"
# alone do not identify the sport. Strong football or first-team evidence is required.
FOOTBALL_SIGNAL=re.compile(r'\b(?:futebol|brasileirao|libertadores|sul americana|sulamericana|copa do brasil|copa do mundo de clubes|mundial de clubes|campeonato (?:carioca|paulista|mineiro|gaucho|baiano|pernambucano|cearense|paranaense|catarinense|goiano|potiguar|paraense|alagoano|sergipano|capixaba|acreano|amazonense|amapaense|brasiliense|maranhense|mato grossense|sul mato grossense|paraibano|piauiense|rondoniense|roraimense|tocantinense)|serie [abcd](?:[1234])?|goleiro(?:s)?|zagueiro(?:s)?|atacante(?:s)?|centroavante(?:s)?|lateral direito|lateral esquerdo|meio campista(?:s)?|volante(?:s)?|bola na rede|gol(?:s)?|goleada|impedimento|penalti(?:s)?|escanteio(?:s)?|gramado|campo de jogo|cartao amarelo|cartao vermelho|jogo treino|artilheiro(?:s)?|artilharia|janela de transferencias|elenco profissional|time profissional|comissao tecnica|treinador|tecnico do time|treino do elenco|elenco (?:inicia|retoma|se reapresenta|treina|segue|realiza)|contratacao|contratacoes|novo reforco|novos reforcos|reforco anunciado|escala(?:cao|coes)|lista de relacionados|relacionados para|pre temporada|departamento medico|camisa (?:9|10)|ferj|cbf|conmebol|fifa)\b')
def football_only(value):
    text=caption_key(value)
    # Recognize common concatenated sport hashtags without matching arbitrary substrings.
    if OTHER_SPORT.search(text) or re.search(r'\b(?:flavolei|flanatacao|flarem[oó]|flabasquete|basqueteflamengo|voleiflamengo|esportesolimpicos|futebolamericano|futsal[a-z0-9]*|basquete[a-z0-9]+|volei[a-z0-9]+)\b',text): return False
    return bool(FOOTBALL_SIGNAL.search(text) or re.search(r'\b(?:brasileirao|libertadores|copadobrasil|futebol|carioca2027|paulistao)[a-z0-9]*\b',text))
def blocked_caption(value):
    return bool(BLOCKED_PATTERN.search(caption_key(value))) or not football_only(value)
def post_key(team_id,mid):
    return hashlib.sha256(('ig:'+str(team_id)+':'+str(mid)).encode()).hexdigest()

class MetaError(Exception):
    def __init__(self, code=0, http=0, subcode=0): self.code=code; self.http=http; self.subcode=subcode
    def label(self):
        if self.code==190 or self.http==401: return 'Token inválido ou expirado. Verifique o Render.'
        if self.code in (4,17,32,613,80004) or self.http==429: return 'Limite da Meta atingido. Pausa automática.'
        if self.code in (10,200,299) or self.http==403: return 'Permissões da Meta insuficientes.'
        if self.code==100: return 'Perfil, campos ou versão indisponíveis. Confira o @ e a configuração.'
        return 'Falha de comunicação com a Meta. Nova tentativa automática.'

def ready(): return ENABLED and bool(TOKEN and re.fullmatch(r'\d+',IG_ID) and re.fullmatch(r'v\d+\.\d+',VERSION))
def config_status():
    if not ENABLED: return 'Instagram desativado: configure META_INSTAGRAM_ENABLED=1 no Render'
    missing=[]
    if not TOKEN: missing.append('META_ACCESS_TOKEN')
    if not re.fullmatch(r'\d+',IG_ID): missing.append('META_IG_USER_ID')
    if not re.fullmatch(r'v\d+\.\d+',VERSION): missing.append('META_GRAPH_VERSION')
    return 'Instagram: verifique '+', '.join(missing) if missing else 'Instagram configurado; aguardando consulta' 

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

# On an unsupported field, retry with the same minimal fields used in the
# successful Graph API Explorer test. No token or raw Meta payload in logs.
BASIC='id,caption,media_type,media_url,permalink,timestamp'
EXTENDED=BASIC+',media_product_type,thumbnail_url,children{media_type,media_url,thumbnail_url}'
basic_only=set()
validated=set()

def request_profile(handle,fields,limit,include_count=False):
    selection='business_discovery.username('+handle+'){username,'+('media_count,' if include_count else '')+'media.limit('+str(limit)+'){'+fields+'}}'
    url='https://graph.facebook.com/'+VERSION+'/'+IG_ID+'?'+urllib.parse.urlencode({'fields':selection})
    req=urllib.request.Request(url,headers={'Authorization':'Bearer '+TOKEN,'Accept':'application/json','User-Agent':'TEAMSPY/14.0'})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=20) as r: raw=json.loads(r.read(3_000_000))
    except urllib.error.HTTPError as e:
        try:
            err=json.loads(e.read(100000)).get('error',{}); code=int(err.get('code',0)); subcode=int(err.get('error_subcode',0))
        except Exception: code=0; subcode=0
        raise MetaError(code,e.code,subcode) from None
    except Exception: raise MetaError() from None
    if 'error' in raw: raise MetaError(raw['error'].get('code',0),subcode=raw['error'].get('error_subcode',0))
    p=raw.get('business_discovery') or {}
    if p.get('username','').lower()!=handle or not isinstance(p.get('media',{}).get('data'),list): raise MetaError(100)
    return p['media']['data']

def fetch_profile(handle):
    if not ready(): raise MetaError()
    handle=username(handle)
    # First call uses the exact field set and limit verified in Graph API Explorer.
    if handle not in validated:
        data=request_profile(handle,BASIC,5,True)
        validated.add(handle)
        return data
    if handle in basic_only: return request_profile(handle,BASIC,5,True)
    try: return request_profile(handle,EXTENDED,20)
    except MetaError as e:
        if e.code!=100 or e.http in (401,403,429): raise
        data=request_profile(handle,BASIC,5,True)
        basic_only.add(handle)
        return data

def normalize_posts(items,team,category):
    out=[]
    for p in items:
        if not isinstance(p,dict): continue
        mid=str(p.get('id','')); link=https_url(p.get('permalink'),True)
        if not re.fullmatch(r'\d{1,40}',mid) or not link: continue
        try:
            published=datetime.fromisoformat(p['timestamp'].replace('Z','+00:00')).astimezone(timezone.utc).isoformat()
        except (ValueError,TypeError,KeyError): continue
        if datetime.fromisoformat(published)<datetime(2026,12,1,3,tzinfo=timezone.utc): continue
        full_caption=str(p.get('caption') or '').strip()
        if blocked_caption(full_caption): continue
        caption=full_caption[:2200]
        kind=p.get('media_type',''); product=p.get('media_product_type','')
        label='Reel' if product=='REELS' or '/reel/' in link else {'VIDEO':'Vídeo','CAROUSEL_ALBUM':'Carrossel','IMAGE':'Foto'}.get(kind,'Publicação')
        gallery=[]
        for m in ([p] if kind!='CAROUSEL_ALBUM' else (p.get('children') or {}).get('data',[])[:20]):
            if not isinstance(m,dict): continue
            typ=m.get('media_type'); url=https_url(m.get('media_url')); poster=https_url(m.get('thumbnail_url')) if typ=='VIDEO' else url
            if poster: gallery.append(poster)
        cover=(gallery[0] if gallery else https_url(p.get('thumbnail_url') if kind=='VIDEO' else p.get('media_url')))
        title=' '.join(caption.split())[:180] or label+' de '+team['name']
        if len(' '.join(caption.split()))>180: title+='…'
        out.append((post_key(team['id'],mid),team['id'],title,'Instagram @'+team['instagram'],link,published,datetime.now(timezone.utc).isoformat(),category(caption),cover,caption,label,json.dumps(gallery,ensure_ascii=False),team['instagram']))
    return out

# V17: fontes jornalísticas fornecidas pelo administrador (não são clubes).
PRESS_HANDLES=tuple("""
centraldoforaam ge.globo andrehernan venecasagrande fabriziorom uolesporte espnbrasil
jorgenicola futebolinterior ne45minutos lancenet tntsportsbr portalenm goalbrasil
revistaplacar gazetaesportiva trivela mercadodofutebol bolavipbrasil diariodetorcedor goleada_info
umdoisesportes nadjapm tretisoficial itatiaiaoficial falagalo13 canalbicagalo ecbahiapontocom
barabahea meubraga meutimao samircarvalho_jornalista vessoni identidadecorinthiana coxanautas
instacoritiba samuelvenancio centraldatocaoficial sitenoataque colunadofla paparazzorubronegro fabriciolopes
netflu victorlessa explosaotricolor esportesopovo futeboles gzhdigital radiogaucha
jbfilhoreporter portaldogremista radiocaxias jornalpioneiro diariodaregiao onossopalestra pvc
canalpdeporco podporco diariodopeixe deolhonopeixe atribunasantos alinnefanelli arqtricolor
arnaldoetironi giovannichacon_ avascainos canaldopedrosa newscolina canaldogarone esportegoiano
sagresonline maisgoias arenarubronegra bahianoticias fogaonet canaldotf falafogao
acidadeonribeirao nsctotal radiochapeco ndmais cadaminuto gazetaweb radioeldorado
4oito olhardireto midianews rdnews portalmorada gazetadelimeira revistacolorada
vozesdogigante cbnmaringa maringapost jc_pe diariodepernambuco dcmais arede.info
doloficial oliberal rclubepara podcast45 dgabc eupraticosport portalabcfc
tribunadonorte acritica portalamazonia jaenoticia rodrigofaraco vozdatorcida jornaldaparaiba
esportesc omunicipio divisaodeacesso dfesportes metropoles cbncampinas jornalperiscopio
folhadelondrina cbnlondrina imirante oimparcial diariodeuberlandia diariodovale focoregional
radioerechim
""".split())
PRESS_ENABLED=os.getenv('META_PRESS_ENABLED','1').strip().lower() in ('1','true','yes','on')

def fetch_press(handle):
    """Same Business Discovery, bounded latest batch. Keep media previews when supported."""
    if not ready(): raise MetaError()
    handle=username(handle)
    if handle not in PRESS_HANDLES: raise ValueError('Fonte não cadastrada')
    if handle in basic_only: return request_profile(handle,BASIC,20,True)
    try: return request_profile(handle,EXTENDED,20)
    except MetaError as e:
        if e.code!=100 or e.http in (401,403,429): raise
        data=request_profile(handle,BASIC,20,True)
        basic_only.add(handle)
        return data
