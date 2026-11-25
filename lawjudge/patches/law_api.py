"""Fixed-host National Law Information API tools; credentials never reach LLMs."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import xml.etree.ElementTree as ET
from urllib.parse import urlencode
import httpx
from local_app.cancellation import check,current
from analysis.references import law_key

BASE='https://www.law.go.kr/DRF/'
MAX_BYTES=8*1024*1024

class LawAPIError(ValueError):pass

def review_date(value=''):
    if not value:return dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date().isoformat()
    if not isinstance(value,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value):raise ValueError('검토 기준일은 YYYY-MM-DD 형식이어야 합니다.')
    try:dt.date.fromisoformat(value)
    except ValueError:raise ValueError('검토 기준일이 올바르지 않습니다.') from None
    return value

def config_path(data_dir):return Path(data_dir)/'law-api.json'

def load_config(data_dir):
    path=config_path(data_dir);value=json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    oc=os.environ.get('LAW_API_OC') or value.get('oc','')
    enabled=os.environ.get('LAW_API_ENABLED','').lower()
    return {'oc':oc,'enabled':enabled not in {'false','0'} if enabled else value.get('enabled',True),
            'review_date':value.get('review_date','')}

def public_config(data_dir):
    value=load_config(data_dir)
    return {'configured':bool(value['oc']),'enabled':value['enabled'],'credential_from_env':bool(os.environ.get('LAW_API_OC')),
            'review_date':value['review_date'],'resolved_review_date':review_date(value['review_date']),
            'selection':'검토 기준일에 적용되는 공표 판본 · 시행 예정 별도 확인','api_host':'www.law.go.kr'}

def save_config(data_dir,data):
    if not isinstance(data,dict):raise ValueError('법령 API 설정이 올바르지 않습니다.')
    value=load_config(data_dir)
    if 'review_date' in data:
        value['review_date']=review_date(data['review_date']) if data['review_date'] else ''
    if 'enabled' in data:
        if not isinstance(data['enabled'],bool):raise ValueError('법령 조회 사용 여부가 올바르지 않습니다.')
        value['enabled']=data['enabled']
    if data.get('clear_oc'):value['oc']=''
    elif data.get('oc'):
        oc=data['oc']
        if not isinstance(oc,str) or not 1<=len(oc.strip())<=160 or any(ord(c)<33 for c in oc.strip()):
            raise ValueError('OC 인증값을 확인해 주세요.')
        value['oc']=oc.strip()
    path=config_path(data_dir);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.tmp');temporary.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8');temporary.replace(path)
    return public_config(data_dir)

def _get(client,url,params):
    """Interrupt even a slow response without logging its credential-bearing URL."""
    control=current.get();done=threading.Event();holder={}
    def read():
        try:
            with client.stream('GET',url,params=params) as response:
                holder['response']=response
                if response.status_code in {401,403}:raise LawAPIError('국가법령정보 API 인증 또는 이용 권한을 확인해 주세요.')
                if response.status_code!=200:raise LawAPIError(f'국가법령정보 API 요청에 실패했습니다. HTTP {response.status_code}')
                chunks=[];size=0
                for chunk in response.iter_bytes():
                    if control and control.event.is_set():return
                    size+=len(chunk)
                    if size>MAX_BYTES:raise LawAPIError('법령 API 응답 크기 제한을 초과했습니다.')
                    chunks.append(chunk)
                holder['data']=b''.join(chunks)
        except Exception as exc:holder['error']=exc
        finally:done.set()
    threading.Thread(target=read,daemon=True,name='law-api-read').start()
    while not done.wait(.05):
        if control and control.event.is_set():
            response=holder.get('response')
            if response is not None:
                try:
                    stream=response.extensions.get('network_stream');sock=stream.get_extra_info('socket') if stream else None
                    if sock:
                        import socket
                        sock.shutdown(socket.SHUT_RDWR)
                    response.close()
                except Exception:pass
            check()
    check()
    if 'error' in holder:
        error=holder['error']
        if isinstance(error,LawAPIError):raise error
        raise LawAPIError('국가법령정보 API에 연결하지 못했습니다. 네트워크와 API 등록 정보를 확인해 주세요.') from None
    return holder.get('data',b'')

def _xml(data):
    if not data or b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():raise LawAPIError('법령 API가 올바른 XML을 반환하지 않았습니다.')
    try:root=ET.fromstring(data)
    except ET.ParseError:raise LawAPIError('법령 API 응답을 읽지 못했습니다. OC 인증값과 API 사용 승인을 확인해 주세요.') from None
    if root.tag.lower() in {'html','error','errors'} or any(root.find('.//'+name) is not None for name in ('에러','오류','error','Error')):
        raise LawAPIError('법령 API가 오류를 반환했습니다. OC 인증값과 API 사용 승인을 확인해 주세요.')
    return root

def _text(element,name):
    node=element.find('.//'+name)
    return ''.join(node.itertext()).strip() if node is not None else ''

def article_parts(value):
    if not isinstance(value,str):raise LawAPIError('조회할 조문 번호가 필요합니다.')
    m=re.fullmatch(r'(?:제\s*)?(\d{1,4})\s*(?:조)?(?:\s*의\s*(\d{1,2}))?',value.strip())
    if not m or int(m[1])<1:raise LawAPIError('조문 번호는 제6조 또는 제6조의2처럼 입력해야 합니다.')
    number,branch=int(m[1]),int(m[2] or 0)
    return number,branch,f'제{number}조'+(f'의{branch}' if branch else ''),f'{number:04d}{branch:02d}'

def _article_text(node):
    lines=[]
    # These content fields are separate nodes in the official XML. Keep every
    # paragraph/item; do not flatten by section heading or drop exception clauses.
    for child in node.iter():
        if child.tag in {'조문내용','항내용','호내용','목내용'}:
            value=''.join(child.itertext()).strip()
            if value:lines.append(value)
    return '\n'.join(lines)

class LawClient:
    def __init__(self,data_dir,transport=None):
        self.data_dir=Path(data_dir);self.config=load_config(data_dir);self.transport=transport
        self.search_cache={};self.article_cache={};self.candidates={};self.documents={};self.http_calls=0
        # JO returns the whole article, even when the caller needs one paragraph.
        # Reuse its verified XML within this review and this exact version only.
        self.article_response_cache={};self.article_response_cache_hits=0
        self.as_of=review_date(self.config.get('review_date',''));self.search_audit=[]
    @property
    def available(self):return bool(self.config['enabled'] and self.config['oc'])
    def _request(self,endpoint,params):
        check()
        if not self.available:raise LawAPIError('상위법령 조회를 사용하려면 국가법령정보 API의 OC 인증값을 설정해 주세요.')
        self.http_calls+=1
        with httpx.Client(timeout=httpx.Timeout(20,connect=8),trust_env=False,follow_redirects=False,transport=self.transport) as client:
            return _xml(_get(client,BASE+endpoint,{'OC':self.config['oc'],'type':'XML',**params}))
    def search(self,query):
        if not isinstance(query,str) or not re.fullmatch(r'[가-힣A-Za-z0-9ㆍ· ()「」｢｣_.\-]{2,120}',query.strip()):
            raise LawAPIError('법령명 검색어를 확인해 주세요. 문서 전체나 URL은 검색어로 사용할 수 없습니다.')
        query=query.strip()
        if query in self.search_cache:return self.search_cache[query]
        today=review_date().replace('-','');as_of=self.as_of.replace('-','')
        params={'target':'eflaw','query':query,'search':1,'nw':'1,2,3' if as_of<today else '2,3',
                'display':100,'page':1,'sort':'efdes'}
        if as_of<today:params['efYd']='19000101~'+as_of
        root=self._request('lawSearch.do',params)
        if root.tag!='LawSearch' and root.find('.//law') is None:
            raise LawAPIError('법령 목록 응답을 확인하지 못했습니다. API 인증 및 사용 승인을 확인해 주세요.')
        versions=[]
        for node in root.findall('.//law'):
            law_id=_text(node,'법령ID');mst=_text(node,'법령일련번호');effective=re.sub(r'\D','',_text(node,'시행일자'))
            if not law_id.isdigit() or not mst.isdigit() or len(effective)!=8:continue
            record={'law_id':law_id,'mst':mst,'law_name':_text(node,'법령명한글'),
                'effective_date':effective,'promulgation_date':re.sub(r'\D','',_text(node,'공포일자')),
                'promulgation_number':_text(node,'공포번호'),'version_kind':_text(node,'현행연혁코드'),
                'law_type':_text(node,'법령구분명'),'ministry':_text(node,'소관부처명'),
                'name_match':'exact' if law_key(_text(node,'법령명한글'))==law_key(query) else
                    'alias' if _text(node,'법령약칭명') and law_key(_text(node,'법령약칭명'))==law_key(query) else 'unconfirmed'}
            if not record['law_name']:continue
            versions.append(record)
        exact=[v for v in versions if v['name_match']!='unconfirmed']
        if exact:versions=exact
        truncated=int(_text(root,'totalCnt') or '0')>100
        rows=[]
        for law_id in dict.fromkeys(v['law_id'] for v in versions):
            group=[v for v in versions if v['law_id']==law_id]
            eligible=[v for v in group if v['effective_date']<=as_of and v['promulgation_date']<=today]
            if not eligible:continue
            record=dict(max(eligible,key=lambda v:(v['effective_date'],v['promulgation_date'],int(v['mst']))))
            upcoming=[{k:v[k] for k in ('mst','effective_date','promulgation_date','promulgation_number','version_kind')}
                      for v in group if v['effective_date']>as_of]
            issues=[]
            if record['name_match']=='unconfirmed':issues.append('검색어와 정식 법령명·약칭이 일치하지 않습니다. 정식 명칭으로 다시 검색해야 합니다.')
            if truncated:issues.append('판본 검색이 100건을 초과해 일부 이력을 확인하지 못했습니다.')
            if record['promulgation_date']>as_of:issues.append('기준일 이후 공포되어 소급 적용 여부를 별도로 확인해야 하는 판본입니다.')
            record.update(law_ref=f'S{len(self.candidates)+1:03d}',review_date=self.as_of,search_query=query,
                review_date_source='user_selected' if self.config.get('review_date') else 'today_kst',
                selection='검토 기준일 이하 시행일의 공표 판본',upcoming_versions=upcoming[:10],selection_issues=issues,
                coverage='official_api_available_versions_only',freshness_guaranteed=False)
            self.candidates[record['law_ref']]=record;rows.append(record)
        self.search_audit.append({'query':query,'review_date':self.as_of,'target':'eflaw','nw':params['nw'],
            'returned_versions':len(versions),'truncated':truncated,'selected':[{k:r[k] for k in ('law_name','law_id','mst','effective_date','promulgation_date')} for r in rows]})
        self.search_cache[query]=rows
        return rows
    def read_article(self,law_ref,article,paragraph=''):
        if law_ref not in self.candidates:raise LawAPIError('검색 결과에 있는 law_ref를 먼저 선택해야 합니다.')
        number,branch,label,jo=article_parts(article);candidate=self.candidates[law_ref]
        if candidate.get('api_target')=='admrul':raise LawAPIError('행정규칙의 별표 외 조문은 이 조회 경로에서 확인하지 못했습니다.')
        if candidate.get('name_match')=='unconfirmed':raise LawAPIError('검색어와 법령명이 일치하지 않습니다. 정식 명칭으로 다시 검색한 뒤 읽어 주세요.')
        if paragraph and not re.fullmatch(r'(?:제)?\d{1,3}(?:항)?',paragraph):raise LawAPIError('항 번호를 확인해 주세요.')
        hang=int(re.sub(r'\D','',paragraph)) if paragraph else 0
        cache_key=(candidate['mst'],candidate['effective_date'],jo,hang,self.as_of)
        if cache_key in self.article_cache:return self.article_cache[cache_key]
        params={'target':'eflaw','MST':candidate['mst'],'efYd':candidate['effective_date'],'JO':jo}
        response_key=(candidate['mst'],candidate['effective_date'],jo,self.as_of)
        root=self.article_response_cache.get(response_key)
        if root is None:
            root=self._request('lawService.do',params)
        else:
            self.article_response_cache_hits+=1
        basic=root.find('기본정보')
        if basic is None:basic=root
        actual={'law_id':_text(basic,'법령ID'),'law_name':_text(basic,'법령명_한글') or _text(basic,'법령명한글'),
            'effective_date':re.sub(r'\D','',_text(basic,'시행일자')),'promulgation_date':re.sub(r'\D','',_text(basic,'공포일자')),
            'promulgation_number':_text(basic,'공포번호')}
        missing=[]
        for key,value in actual.items():
            expected=candidate.get(key,'')
            if not value or not expected:missing.append(key);continue
            same=law_key(value)==law_key(expected) if key=='law_name' else int(value)==int(expected) if key in {'law_id','promulgation_number'} and value.isdigit() and expected.isdigit() else value==expected
            if not same:raise LawAPIError('검색 목록과 본문의 법령명·ID·시행일·공포정보가 일치하지 않습니다. 다른 판본을 근거로 사용하지 않습니다. ('+key+')')
        found=[]
        for node in root.findall('.//조문단위'):
            if _text(node,'조문여부') not in {'','조문'}:continue
            raw=_text(node,'조문번호');extra=_text(node,'조문가지번호') or '0'
            if raw.isdigit() and extra.isdigit() and int(raw)==number and int(extra)==branch:found.append(node)
        if len(found)!=1:raise LawAPIError('요청한 조문 원문을 하나로 확인하지 못했습니다. 조문 번호와 시행일을 확인해 주세요.')
        node=found[0];text=_article_text(node)
        article_date=re.sub(r'\D','',_text(node,'조문시행일자'))
        if article_date and article_date>candidate['review_date'].replace('-',''):
            raise LawAPIError('조회한 조문의 시행일이 검토 기준일 이후입니다. 현재 적용 근거로 사용하지 않습니다.')
        self.article_response_cache[response_key]=root
        if hang:
            circled=chr(0x2460+hang-1) if 1<=hang<=20 else None
            parts=[p for p in node.findall('항') if _text(p,'항번호') in {str(hang),f'제{hang}항',circled}]
            if len(parts)!=1:raise LawAPIError('요청한 항을 확인하지 못했습니다. 조 전체를 조회해 주세요.')
            text=_article_text(parts[0]);label+=f' 제{hang}항'
        if not text:raise LawAPIError('조회한 조문의 본문이 비어 있습니다.')
        if len(text)>10000:raise LawAPIError('조문이 길어 전체를 안전하게 전달하지 못했습니다. 필요한 항을 지정해 다시 조회해 주세요.')
        now=dt.datetime.now(dt.timezone.utc).isoformat();digest=hashlib.sha256(text.encode()).hexdigest()
        paragraph_numbers=[]
        for part in node.findall('항'):
            raw=_text(part,'항번호')
            value=(ord(raw)-0x2460+1) if len(raw)==1 and '\u2460'<=raw<='\u2473' else int(re.sub(r'\D','',raw) or 0)
            if value and (not hang or value==hang):paragraph_numbers.append(value)
        record={**candidate,'record_id':f'L{len(self.documents)+1:03d}','article':label,'article_title':_text(node,'조문제목'),
            'article_effective_date':article_date,'response_metadata':actual,
            'version_verification':'metadata_incomplete' if missing else 'matched_metadata',
            'version_notes':candidate.get('selection_issues',[])+(['본문의 판본 메타데이터가 일부 없어 버전 확인이 제한됩니다: '+', '.join(missing)] if missing else []),
            'paragraph_numbers':paragraph_numbers,
            'original_excerpt':text,'retrieved_at':now,'content_sha256':digest,
            'source_url':'https://www.law.go.kr/LSW/lsInfoP.do?'+urlencode({'lsiSeq':candidate['mst'],'efYd':candidate['effective_date']})}
        self.documents[record['record_id']]=record;self.article_cache[cache_key]=record
        directory=self.data_dir/'law-snapshots';directory.mkdir(parents=True,exist_ok=True)
        file=directory/(hashlib.sha256(json.dumps(cache_key).encode()).hexdigest()+'-'+digest[:12]+'.json')
        temporary=file.with_suffix('.tmp');temporary.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8');temporary.replace(file)
        return record

def check_connection(data_dir):
    client=LawClient(data_dir);rows=client.search('행정규제기본법')
    if not rows:raise LawAPIError('연결 응답은 받았으나 확인용 법령을 찾지 못했습니다. API 승인 분야를 확인해 주세요.')
    return {'ok':True,'message':'국가법령정보 API 연결을 확인했습니다.','sample_laws':[r['law_name'] for r in rows]}
