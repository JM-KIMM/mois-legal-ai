# Appended to analysis.law_api at build time; uses the same cancellation,
# credential handling, fixed-host transport and snapshot store.
from urllib.parse import urljoin, urlsplit, parse_qs

ANNEX_REF = re.compile(r'별\s*표\s*(\d{1,4})(?:\s*의\s*(\d{1,2}))?(?:\s+(\d+(?:\.\d+)+))?')

def annex_references(text, law_name, aliases=None):
    aliases=aliases or {};result=[];text=text or ''
    for match in ANNEX_REF.finditer(text):
        line_start=text.rfind('\n',0,match.start())+1
        prefix=text[line_start:match.start()]
        # Uploaded annex captions describe the proposed document, not an
        # instruction to replace it with the API's existing annex.
        if re.fullmatch(r'\s*[\[［]',prefix) and re.match(r'\s*[\]］]',text[match.end():]):continue
        name=law_name
        before=text[max(0,match.start()-180):match.start()]
        explicit=re.search(r'[「｢]([^」｣\n]+)[」｣]\s*(?:(?:의|에\s*따른|에서\s*정한)\s*)?$',before)
        if explicit:name=canonical_law_name(explicit[1])
        else:
            for alias in sorted(aliases,key=len,reverse=True):
                if re.search(r'(?<![가-힣A-Za-z])'+re.escape(alias)+r'\s*(?:의\s*)?$',before):name=aliases[alias];break
        number=str(int(match[1]));branch=str(int(match[2])) if match[2] else ''
        label='별표 '+number+('의'+branch if branch else '')
        result.append({'law_name':name,'article':label,'paragraph':'','item':match[3] or '',
            'annex_number':number,'annex_branch':branch,'reference_kind':'annex',
            'reference_text':match[0],'start':match.start(),'end':match.end(),'resolution':'explicit_annex'})
    return result

def _annex_url(value):
    url=urljoin('https://www.law.go.kr',value)
    parts=urlsplit(url)
    if (parts.scheme not in {'http','https'} or parts.hostname not in {'law.go.kr','www.law.go.kr'}
            or parts.username or parts.password or parts.port not in {None,80,443}
            or parts.path!='/LSW/flDownload.do' or parts.fragment):
        raise LawAPIError('공식 별표 PDF 다운로드 주소를 확인하지 못했습니다.')
    query=parse_qs(parts.query)
    if len(query.get('flSeq',[]))!=1 or not query['flSeq'][0].isdigit() or any(k.lower() in {'oc','token','key'} for k in query):
        raise LawAPIError('공식 별표 PDF 파일 식별자를 확인하지 못했습니다.')
    return 'https://www.law.go.kr'+parts.path+'?'+parts.query

def _search_annex_law(self,query):
    rows=self.search(query)
    if any(r.get('name_match') in {'exact','alias'} for r in rows):return rows
    cache=getattr(self,'annex_search_cache',None)
    if cache is None:self.annex_search_cache={};cache=self.annex_search_cache
    if query in cache:return cache[query]
    versions=[];truncated=False
    for nw in ('1','2'):
        root=self._request('lawSearch.do',{'target':'admrul','query':query,'search':1,'nw':nw,'display':100,'page':1,'sort':'ddes'})
        truncated=truncated or int(_text(root,'totalCnt') or '0')>100
        for node in root.findall('.//admrul'):
            name=_text(node,'행정규칙명');mst=_text(node,'행정규칙일련번호');identity=_text(node,'행정규칙ID')
            effective=re.sub(r'\D','',_text(node,'시행일자'));promulgated=re.sub(r'\D','',_text(node,'발령일자'))
            if law_key(name)!=law_key(query) or not mst.isdigit() or not identity.isdigit() or len(effective)!=8 or len(promulgated)!=8:continue
            if effective>self.as_of.replace('-','') or promulgated>review_date().replace('-',''):continue
            versions.append({'law_id':identity,'mst':mst,'law_name':name,'effective_date':effective,
                'promulgation_date':promulgated,'promulgation_number':_text(node,'발령번호'),
                'api_target':'admrul','name_match':'exact','search_query':query,'review_date':self.as_of,
                'selection_issues':['행정규칙 검색이 100건을 초과해 일부 판본을 확인하지 못했습니다.'] if truncated else [],
                'freshness_guaranteed':False,'coverage':'official_api_available_versions_only'})
    selected=[]
    for identity in dict.fromkeys(v['law_id'] for v in versions):
        record=dict(max((v for v in versions if v['law_id']==identity),key=lambda v:(v['effective_date'],v['promulgation_date'],int(v['mst']))))
        if truncated:record['selection_issues']=list(dict.fromkeys(record['selection_issues']+['행정규칙 검색이 100건을 초과해 일부 판본을 확인하지 못했습니다.']))
        if record['promulgation_date']>self.as_of.replace('-',''):record['selection_issues'].append('검토 기준일 이후 발령된 판본이므로 소급 적용 여부를 별도로 확인해야 합니다.')
        record['law_ref']=f'S{len(self.candidates)+1:03d}';self.candidates[record['law_ref']]=record;selected.append(record)
    self.search_audit.append({'query':query,'review_date':self.as_of,'target':'admrul','truncated':truncated,
        'selected':[{k:r[k] for k in ('law_name','law_id','mst','effective_date','promulgation_date')} for r in selected]})
    cache[query]=selected;self.search_cache[query]=selected
    return selected

def _annex_version(root,candidate):
    admin=candidate.get('api_target')=='admrul'
    basic=root.find('기본정보')
    if basic is None:basic=root
    fields={'law_id':'행정규칙ID' if admin else '법령ID',
        'law_name':'행정규칙명' if admin else '법령명_한글',
        'effective_date':'시행일자','promulgation_date':'발령일자' if admin else '공포일자',
        'promulgation_number':'발령번호' if admin else '공포번호'}
    actual={key:_text(basic,tag) for key,tag in fields.items()}
    if not actual['law_name'] and not admin:actual['law_name']=_text(basic,'법령명한글')
    for key in ('effective_date','promulgation_date'):actual[key]=re.sub(r'\D','',actual[key])
    missing=[]
    for key,value in actual.items():
        expected=candidate.get(key,'')
        if not value or not expected:missing.append(key);continue
        same=law_key(value)==law_key(expected) if key=='law_name' else int(value)==int(expected) if key in {'law_id','promulgation_number'} and value.isdigit() and expected.isdigit() else value==expected
        if not same:raise LawAPIError('별표 조회의 법령명·판본 정보가 검색 결과와 일치하지 않습니다. ('+key+')')
    if 'law_name' in missing or 'effective_date' in missing:raise LawAPIError('별표가 속한 법령명과 시행일을 응답에서 확인하지 못했습니다.')
    return actual,missing

def _pdf_annex_extract(self,data):
    from ingestion.preprocess import run_engine
    from ingestion.parsers import DocumentError
    digest=hashlib.sha256(data).hexdigest();directory=self.data_dir/'law-annexes';directory.mkdir(parents=True,exist_ok=True)
    raw_path=directory/(digest+'.pdf');parsed_path=directory/(digest+'.kordoc-v1.json')
    if parsed_path.is_file():return json.loads(parsed_path.read_text(encoding='utf-8')),digest
    def save(path,value):
        temporary=path.with_suffix(path.suffix+'.tmp');temporary.write_bytes(value);check();temporary.replace(path)
    save(raw_path,data)
    try:
        parsed=run_engine(data,'.pdf','text')
        warnings=json.dumps(parsed.get('warnings',[]),ensure_ascii=False)
        if not _annex_blocks_text(parsed)[0].strip() or re.search(r'NEEDS_OCR|SKIPPED_IMAGE|OCR_REQUIRED',warnings,re.I):
            parsed=run_engine(data,'.pdf','ocr')
    except DocumentError as exc:raise LawAPIError('별표 PDF의 텍스트·표 또는 OCR을 읽지 못했습니다. '+str(exc)) from None
    save(parsed_path,json.dumps(parsed,ensure_ascii=False).encode('utf-8'))
    return parsed,digest

def _annex_blocks_text(parsed):
    lines=[];pages=set();tables=0
    def visit(blocks):
        nonlocal tables
        for block in blocks:
            page=block.get('pageNumber',block.get('page',block.get('bbox',{}).get('page')))
            if isinstance(page,int):pages.add(page)
            table=block.get('table')
            if table:
                tables+=1
                if table.get('caption'):lines.append(table['caption'])
                for row in table.get('cells',[]):
                    lines.append(' | '.join(str(c.get('text','')) if c.get('rowSpan',1)!=0 and c.get('colSpan',1)!=0 else '' for c in row))
            elif block.get('text'):lines.append(block['text'])
            visit(block.get('children',[]))
    visit(parsed.get('blocks',[]))
    if not any(line.strip() for line in lines):
        lines=[line.get('text','') for page in parsed.get('ocrLines',[]) for line in page.get('lines',[])]
    return '\n'.join(lines).strip(),sorted(pages),tables

def _read_annex(self,law_ref,annex,section=''):
    from analysis.references import canonical_law_name
    if law_ref not in self.candidates:raise LawAPIError('검색 결과의 법령을 먼저 선택해야 합니다.')
    match=re.fullmatch(r'별표\s*(\d{1,4})(?:\s*의\s*(\d{1,2}))?',annex)
    if not match:raise LawAPIError('별표 번호를 확인해 주세요.')
    number,branch=int(match[1]),int(match[2] or 0);candidate=self.candidates[law_ref]
    if candidate.get('name_match') not in {'exact','alias'}:raise LawAPIError('별표가 속한 법령의 정식 명칭을 확인하지 못했습니다.')
    if section and not re.fullmatch(r'\d+(?:\.\d+)+',section):raise LawAPIError('별표 하위 항목 번호를 확인해 주세요.')
    key=(candidate.get('api_target','eflaw'),candidate['mst'],candidate['effective_date'],number,branch,section,self.as_of)
    if not hasattr(self,'annex_cache'):self.annex_cache={};self.annex_root_cache={}
    if key in self.annex_cache:return self.annex_cache[key]
    root_key=key[:3]
    if root_key not in self.annex_root_cache:
        params={'target':'admrul','ID':candidate['mst']} if candidate.get('api_target')=='admrul' else {'target':'eflaw','MST':candidate['mst'],'efYd':candidate['effective_date']}
        self.annex_root_cache[root_key]=self._request('lawService.do',params)
    root=self.annex_root_cache[root_key];actual,missing=_annex_version(root,candidate)
    nodes=[]
    for node in root.findall('.//별표단위'):
        raw=_text(node,'별표번호');extra=_text(node,'별표가지번호') or '0'
        if raw.isdigit() and extra.isdigit() and int(raw)==number and int(extra)==branch and '별지' not in _text(node,'별표구분'):nodes.append(node)
    if len(nodes)!=1:raise LawAPIError('지정한 판본에서 해당 별표를 하나로 확인하지 못했습니다.')
    node=nodes[0];effective=re.sub(r'\D','',_text(node,'별표시행일자'))
    if effective and effective>self.as_of.replace('-',''):raise LawAPIError('별표 시행일이 검토 기준일 이후입니다.')
    title=_text(node,'별표제목') or _text(node,'별표제목문자열');label='별표 '+str(number)+('의'+str(branch) if branch else '')
    notes=list(candidate.get('selection_issues',[]));pages=[];tables=0;attachment_digest='';url='';method='official_annex_xml'
    if missing:notes.append('별표 조회의 판본 메타데이터가 일부 없어 확인이 제한됩니다: '+', '.join(missing))
    link=_text(node,'별표서식PDF파일링크')
    if link:
        url=_annex_url(link)
        if not hasattr(self,'annex_pdf_cache'):self.annex_pdf_cache={}
        if url not in self.annex_pdf_cache:
            self.http_calls+=1
            with httpx.Client(timeout=httpx.Timeout(30,connect=8),trust_env=False,follow_redirects=False,transport=self.transport) as client:
                data=_get(client,url,{}) # Never send OC or other API credentials to attachment links.
            if not data.lstrip().startswith(b'%PDF-'):raise LawAPIError('별표 첨부파일이 PDF 형식인지 확인하지 못했습니다.')
            self.annex_pdf_cache[url]=_pdf_annex_extract(self,data)
        parsed,attachment_digest=self.annex_pdf_cache[url];text,pages,tables=_annex_blocks_text(parsed)
        method='kordoc_pdf_ocr' if parsed.get('ocrLines') else 'kordoc_pdf_text'
        if method=='kordoc_pdf_ocr':notes.append('별표 PDF를 OCR로 읽었습니다. 숫자·단위·표의 행열 대응은 원본과 대조해야 합니다.')
        remaining=json.dumps(parsed.get('warnings',[]),ensure_ascii=False)
        if re.search(r'NEEDS_OCR|SKIPPED_IMAGE|OCR_REQUIRED',remaining,re.I):notes.append('별표 PDF에 인식하지 못한 이미지·문자가 남아 있을 수 있습니다.')
        header=re.search(r'[\[［]\s*별\s*표\s*(\d{1,4})(?:\s*의\s*(\d{1,2}))?\s*[\]］]',text[:2500])
        if header and (int(header[1])!=number or int(header[2] or 0)!=branch):
            raise LawAPIError('PDF 본문에 표시된 별표 번호가 API의 별표 번호와 일치하지 않습니다.')
        if header:
            prefix=text[text.rfind('\n',0,header.start())+1:header.start()].strip()
            if prefix.startswith('■') and law_key(prefix.lstrip('■').strip())!=law_key(candidate['law_name']):
                raise LawAPIError('PDF 머리말의 법령명이 별표를 조회한 법령명과 일치하지 않습니다.')
        if not header:notes.append('PDF 본문에 별표 번호 표시가 없어 API의 첨부 연결 정보로 식별했습니다.')
    else:text=_text(node,'별표내용')
    if not text or len(re.sub(r'\s+','',text))<20 or text.strip() in {title,label+' '+title}:raise LawAPIError('별표 제목만 있고 검토할 PDF·별표 본문을 확보하지 못했습니다.')
    if section:
        pattern=re.compile(r'(?m)^\s*'+re.escape(section)+r'(?=\s|[)（(])')
        matches=[m for m in pattern.finditer(text) if not re.search(r'(?:\.{3,}|·{3,}|…+)\s*\d+\s*$',text[m.start():text.find('\n',m.end()) if '\n' in text[m.end():] else len(text)])]
        if not matches:raise LawAPIError('별표 PDF에서 요청한 하위 항목 번호를 확인하지 못했습니다.')
        if len(matches)>1:raise LawAPIError('별표 PDF의 하위 항목 번호가 여러 위치에 있어 본문 위치를 하나로 확인하지 못했습니다.')
        selected=matches[0];end=len(text)
        for heading in re.finditer(r'(?m)^\s*(\d+(?:\.\d+)+)(?=\s|[)（(])',text[selected.end():]):
            if not heading[1].startswith(section+'.'):
                end=selected.end()+heading.start();break
        text=label+' '+title+'\n'+text[selected.start():end].strip()
    if len(text)>200000:raise LawAPIError('별표 본문이 보관량 한도를 초과했습니다. 필요한 하위 항목을 확인해 주세요.')
    digest=hashlib.sha256(text.encode()).hexdigest()
    record={**candidate,'record_id':f'L{len(self.documents)+1:03d}','article':label+(' '+section if section else ''),
        'article_title':title,'reference_kind':'annex','annex_number':number,'annex_branch':branch,'annex_section':section,
        'article_effective_date':effective,'response_metadata':actual,'version_verification':'metadata_incomplete' if missing else 'matched_metadata',
        'version_notes':list(dict.fromkeys(notes)),'original_excerpt':text,'retrieved_at':dt.datetime.now(dt.timezone.utc).isoformat(),
        'content_sha256':digest,'attachment_sha256':attachment_digest,'extraction_method':method,'source_pages':pages,'source_tables':tables,
        'source_pages_scope':'attachment',
        'source_url':url or ('https://www.law.go.kr/LSW/admRulInfoP.do?'+urlencode({'admRulSeq':candidate['mst']}) if candidate.get('api_target')=='admrul' else 'https://www.law.go.kr/LSW/lsInfoP.do?'+urlencode({'lsiSeq':candidate['mst'],'efYd':candidate['effective_date']}))}
    self.documents[record['record_id']]=record;self.annex_cache[key]=record
    directory=self.data_dir/'law-snapshots';directory.mkdir(parents=True,exist_ok=True)
    destination=directory/('annex-'+hashlib.sha256(json.dumps(key).encode()).hexdigest()+'-'+digest[:12]+'.json')
    temporary=destination.with_suffix('.tmp');temporary.write_text(json.dumps(record,ensure_ascii=False),encoding='utf-8');check();temporary.replace(destination)
    return record

# canonical_law_name is used by the reference parser as well as the client.
from analysis.references import canonical_law_name
LawClient.search_annex_law=_search_annex_law
LawClient.read_annex=_read_annex
