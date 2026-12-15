"""V18: conservative BID ingestion, no invented private endpoints or CAPTCHA bypass."""
import csv, io, re, unicodedata, hashlib, urllib.request, urllib.error, urllib.parse, socket, ssl
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser

SOURCE='https://bid.cbf.com.br/home'
ROOT_SOURCE='https://bid.cbf.com.br/'

class BIDError(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail); self.code=code
BR=timezone(timedelta(hours=-3))
CUTOFF=datetime(2026,12,1,tzinfo=BR)
INTERVAL=300
MAX_BYTES=2_000_000

def norm(s):
    return re.sub(r'[^a-z0-9]+',' ',''.join(c for c in unicodedata.normalize('NFKD',str(s).lower()) if not unicodedata.combining(c))).strip()

def date(s):
    s=str(s).strip()
    try: d=datetime.fromisoformat(s.replace('Z','+00:00'))
    except ValueError:
        for fmt in ('%d/%m/%Y %H:%M:%S','%d/%m/%Y %H:%M','%d/%m/%Y'):
            try: d=datetime.strptime(s,fmt); break
            except ValueError: continue
        else: raise ValueError('Data de publicação inválida.')
    return (d if d.tzinfo else d.replace(tzinfo=BR)).astimezone(timezone.utc)

FIELDS={
 'athlete':{'nome','atleta','nome do atleta','nome atleta','nome completo','profissional','nome do profissional'},
 'club':{'clube','equipe','nome do clube','nome clube'}, 'uf':{'uf','estado','federacao','uf clube'},
 'kind':{'tipo','tipo de contrato','tipo contrato','movimentacao','tipo de movimentacao','tipo de registro'},
 'published':{'publicacao','data publicacao','data de publicacao','data do bid','data bid','data e hora de publicacao','data hora publicacao'},
 'sex':{'sexo','genero'}, 'category':{'categoria','categoria do atleta','tipo de vinculo','vinculo','categoria de registro'},
}
REQUIRED=set(FIELDS)

def records(headers,rows):
    keys=[next((k for k,v in FIELDS.items() if norm(h) in v),None) for h in headers]
    if not REQUIRED.issubset(keys) or any(keys.count(k)!=1 for k in REQUIRED):
        raise ValueError('Colunas necessárias: atleta, clube, UF, tipo, data de publicação, sexo, categoria.')
    return [{k:str(v).strip() for k,v in zip(keys,row) if k} for row in rows if len(row)==len(headers) and any(str(x).strip() for x in row)]

def parse_csv(text):
    text=text.strip().lstrip('\ufeff')
    if not text: raise ValueError('Cole os registros com o cabeçalho.')
    delimiter='\t' if '\t' in text.splitlines()[0] else ';'
    rows=list(csv.reader(io.StringIO(text),delimiter=delimiter))
    if len(rows)>501: raise ValueError('Importe até 500 registros por vez.')
    return records(rows[0],rows[1:])

class Tables(HTMLParser):
    def __init__(self): super().__init__(convert_charrefs=True); self.tables=[]; self.table=None; self.row=None; self.cell=None
    def handle_starttag(self,tag,attrs):
        if tag=='table' and self.table is None: self.table=[]
        elif tag=='tr' and self.table is not None: self.row=[]
        elif tag in ('th','td') and self.row is not None: self.cell=[]
    def handle_data(self,data):
        if self.cell is not None: self.cell.append(data)
    def handle_endtag(self,tag):
        if tag in ('th','td') and self.cell is not None and self.row is not None:
            self.row.append(' '.join(''.join(self.cell).split())); self.cell=None
        elif tag=='tr' and self.row is not None and self.table is not None:
            if self.row: self.table.append(self.row)
            self.row=None; self.cell=None
        elif tag=='table' and self.table is not None:
            if self.table: self.tables.append(self.table)
            self.table=None; self.row=None; self.cell=None

def parse_html(html):
    p=Tables(); p.feed(html); result=[]; matched=False
    for table in p.tables:
        try: result.extend(records(table[0],table[1:])); matched=True
        except ValueError: continue
    if not matched:
        if not p.tables: raise BIDError('sem_tabela','HTTP respondeu, mas não trouxe tabela HTML. O portal pode exigir JavaScript ou seleção de data.')
        found=set()
        for table in p.tables:
            for h in table[0]:
                found.update(k for k,v in FIELDS.items() if norm(h) in v)
        missing=', '.join(sorted(REQUIRED-found)) or 'cabeçalhos ambíguos ou distribuídos em tabelas diferentes'
        raise BIDError('colunas_incompativeis',f'{len(p.tables)} tabela(s) HTML; campos não reconhecidos: {missing}.')
    return result

class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        u=urllib.parse.urlsplit(newurl)
        if u.scheme!='https' or u.hostname!='bid.cbf.com.br' or u.username or u.password: raise ValueError('Redirecionamento fora do BID oficial.')
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def fetch():
    opener=urllib.request.build_opener(OfficialRedirect())
    for url in (SOURCE,ROOT_SOURCE):
        req=urllib.request.Request(url,headers={'User-Agent':'TeamSpy/18.1 (consulta publica BID; intervalo 5 minutos)','Accept':'text/html,application/xhtml+xml'})
        try:
            with opener.open(req,timeout=15) as r:
                if r.headers.get_content_type() not in ('text/html','application/xhtml+xml'): raise BIDError('formato','O servidor respondeu com formato diferente de HTML.')
                data=r.read(MAX_BYTES+1)
                if len(data)>MAX_BYTES: raise BIDError('tamanho','Resposta do BID acima do limite de leitura.')
                return parse_html(data.decode(r.headers.get_content_charset() or 'utf-8',errors='replace'))
        except urllib.error.HTTPError as e:
            if e.code in (404,410) and url==SOURCE: continue
            hint={401:'Acesso exige autenticação.',403:'Acesso recusado pelo servidor.',429:'Limite de consultas atingido.',404:'Página não encontrada.'}.get(e.code,'Servidor retornou erro HTTP.')
            raise BIDError('http_'+str(e.code),f'HTTP {e.code} — {hint}') from e
        except urllib.error.URLError as e:
            reason=e.reason
            if isinstance(reason,socket.gaierror): raise BIDError('dns','Falha de DNS: servidor não resolveu bid.cbf.com.br.') from e
            if isinstance(reason,ssl.SSLError): raise BIDError('tls','Falha de conexão HTTPS/TLS com o BID.') from e
            if isinstance(reason,TimeoutError): raise BIDError('timeout','BID não respondeu dentro do tempo limite.') from e
            raise BIDError('conexao','Não foi possível estabelecer conexão com o BID.') from e
        except TimeoutError as e: raise BIDError('timeout','BID não respondeu dentro do tempo limite.') from e
        except ssl.SSLError as e: raise BIDError('tls','Falha de conexão HTTPS/TLS com o BID.') from e

def movement(kind):
    n=norm(kind)
    if re.search(r'\b(rescisao|rescindido)\b',n): return 'rescisao','teve a rescisão publicada no BID!'
    if re.search(r'\b(cancelamento|anulacao|reversao)\b',n): return 'outros','teve atualização de registro no BID!'
    if re.search(r'\b(renovacao|prorrogacao|aditivo)\b',n): return 'renovacao','renovou contrato!'
    if re.search(r'\b(retorno|reintegracao)\b',n) and 'emprestimo' in n: return 'retorno','retornou de empréstimo!'
    if re.search(r'\b(emprestimo|cessao temporaria|transferencia temporaria)\b',n): return 'emprestimo','teve empréstimo publicado no BID!'
    if re.search(r'\b(encerramento|termino|fim de contrato)\b',n): return 'encerramento','teve o encerramento do vínculo publicado!'
    if re.search(r'\btransferencia\b',n): return 'transferencia','teve transferência registrada no BID!'
    if n in {'contrato definitivo','novo contrato','contratacao','contrato profissional','contrato de trabalho profissional','primeiro contrato profissional'}: return 'contratacao','contratado no BID!'
    return 'outros','registrado no BID!'

def club_lookup(teams):
    result={}
    import json
    for t in teams:
        if t.get('kind')!='club' or not re.fullmatch('[A-Z]{2}',t.get('uf','')): continue
        try: aliases=json.loads(t.get('aliases') or '[]')
        except (ValueError,TypeError): aliases=[]
        if not isinstance(aliases,list): aliases=[]
        names=[t['name'],t.get('catalog_key','').partition(':')[2]]+aliases
        for n in names:
            k=(norm(n),t['uf'])
            if k[0]: result.setdefault(k,{})[t['id']]=t
    return result

def make_rows(records,teams,manual=False):
    lookup=club_lookup(teams); rows=[]; stats={'received':len(records),'accepted':0,'unmatched':0,'excluded':0,'invalid':0}
    for r in records:
        try:
            name=r['athlete'].strip(); kind=r['kind'].strip(); published=date(r['published']); club=r['club'].strip(); uf=r['uf'].upper().strip()
            if not name or len(name)>180 or not kind or len(kind)>180 or not club or published>datetime.now(timezone.utc)+timedelta(minutes=5): raise ValueError()
            cat=norm(r['category']); sex=norm(r['sex'])
            if published<CUTOFF or sex not in {'m','masculino','male','1'} or not re.search(r'\bprofissional\b',cat) or re.search(r'\b(nao|amador|base|feminino|sub|futsal|areia)\b',cat): stats['excluded']+=1; continue
            hits=lookup.get((norm(club),uf),{})
            if len(hits)!=1: stats['unmatched']+=1; continue
            t=next(iter(hits.values())); typ,verb=movement(kind)
            stamp=published.isoformat(); title=name+' '+verb
            ident='bid:'+hashlib.sha256(f'{t["id"]}|{norm(name)}|{norm(kind)}|{stamp}'.encode()).hexdigest()
            rows.append((ident,t['id'],title,'BID CBF · Importação manual' if manual else 'BID CBF',SOURCE,stamp,datetime.now(timezone.utc).isoformat(),'BID CBF','',kind,typ,'bid'))
        except (ValueError,KeyError,TypeError,AttributeError): stats['invalid']+=1
    stats['accepted']=len(rows); return rows,stats

def store(c,rows):
    # Manual imports never downgrade an already directly collected record.
    sql="""INSERT INTO news(id,team_id,title,source,url,published,found,category,image,caption,media_type,channel) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING"""
    if not rows: return 0
    added=max(0,c.executemany(sql,rows).rowcount)
    for r in rows:
        if r[3]=='BID CBF': c.execute("UPDATE news SET source=? WHERE id=? AND channel='bid'",(r[3],r[0]))
    return added
