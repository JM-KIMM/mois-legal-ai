"""Resolve explicit references directly; ask the model only about ambiguity."""
import copy,re,time
from types import SimpleNamespace
from analysis.law_api import LawAPIError,article_parts,annex_references
from analysis.provider import ModelUnavailable
from analysis.references import canonical_law_name,citation_refs,input_context,law_key
from core.models import LawAction
from local_app.cancellation import check,report

def ref_key(ref):return (law_key(ref.get('law_name','')),ref.get('article',''),ref.get('item','') if ref.get('reference_kind')=='annex' else ref.get('paragraph',''))

def candidate_matches(candidate,name):
    return law_key(candidate.get('law_name',''))==law_key(name) or (
        candidate.get('name_match') in {'exact','alias'} and law_key(candidate.get('search_query',''))==law_key(name))

def covering_source(ref,sources):
    for doc in sources:
        if law_key(doc['law_name'])!=law_key(ref['law_name']) and law_key(doc.get('search_query',''))!=law_key(ref['law_name']):continue
        if ref.get('reference_kind')=='annex':
            label='별표 '+str(doc.get('annex_number',''))+('의'+str(doc['annex_branch']) if doc.get('annex_branch') else '')
            if doc.get('reference_kind')=='annex' and label==ref['article'] and (not doc.get('annex_section') or doc['annex_section']==ref.get('item','')):return doc
            continue
        if doc['article'].split()[0]!=ref['article']:continue
        selected=re.search(r'제(\d+)항',doc['article'])
        if not selected or ref.get('paragraph')==selected[1]:return doc
    return None

def context_sources(sources,max_chars):
    """Bound final model input separately from the complete retrieval archive."""
    selected=[];used=0
    for doc in sources:
        if len(selected)>=8:break
        text=doc['original_excerpt'];remaining=max_chars-used
        if remaining<100:break
        if len(text)<=remaining:
            selected.append(doc);used+=len(text);continue
        # Keep complete source lines rather than cutting an arbitrary sentence.
        excerpt=''
        for line in text.splitlines(keepends=True):
            if len(excerpt)+len(line)>remaining:break
            excerpt+=line
        if len(excerpt.strip())>=40:
            part=copy.deepcopy(doc);part['original_excerpt']=excerpt.rstrip();part['context_excerpt_only']=True
            selected.append(part);used+=len(part['original_excerpt'])
    return selected

def retrieve(provider,client,amendment,context,hints,limits):
    if not client.available:
        status='disabled' if not client.config['enabled'] else 'not_configured'
        note='상위·관련 법령 조회가 꺼져 있어 위임관계와 최신 원문을 확인하지 못했습니다.' if status=='disabled' else '국가법령정보 API의 OC가 설정되지 않아 상위·관련 법령 원문을 확인하지 못했습니다.'
        return {'status':status,'sources':[],'context_sources':[],'trace':[],'notes':[note],'unresolved_references':[],'reference_graph':{}}
    start=time.monotonic();sources=[];trace=[];notes=[];candidates={};discovered={};edges=[];blocked={};scanned=set()
    finished=False;stop='';steps=0;last_doc=None
    planner_calls=0;automatic_actions=0;model_actions=set();prefer_paragraph=set()
    initial_http_calls=client.http_calls
    initial_response_hits=getattr(client,'article_response_cache_hits',0)
    version={'review_date':client.as_of,'date_source':'user_selected' if client.config.get('review_date') else 'today_kst',
        'policy':'기준일 이하 시행일의 API 공개 판본. 입력 개정안 원문은 별도 자료로 유지합니다.',
        'freshness_guaranteed':False,'api_scope':'국가법령정보센터 공개 판본만 확인하며 미공표·미반영 개정안의 최신성은 보장하지 않습니다.'}
    source_context=getattr(amendment,'document_context',{}) or input_context(amendment.law_name,amendment.article_id,amendment.old_text,amendment.new_text)
    dates=[d['date'] for d in source_context.get('labelled_dates',[]) if d['kind']=='effective' and d.get('side')=='new_text']
    if dates and any(d!=client.as_of for d in dates):notes.append('입력 개정안의 명시된 시행일과 법령 조회 기준일이 다릅니다. 조문별 시행일·경과조치 및 API 반영 여부를 확인해 주세요. (입력 '+', '.join(sorted(set(dates)))+' / 기준일 '+client.as_of+')')
    own=canonical_law_name(amendment.law_name or context.get('law_name',''))
    root_article=amendment.article_id.split()[0];root_key=(law_key(own),root_article)
    def scan(text,law_name,origin,depth,aliases=None):
        base=re.sub(r'\s*시행(?:령|규칙)$','',canonical_law_name(law_name)).strip()
        names=({'법':base,'영':base+' 시행령','시행령':base+' 시행령','시행규칙':base+' 시행규칙'} if base else {})
        names.update(aliases or {})
        # Definitions belong to the source containing them, never another law.
        for m in re.finditer(r'[「｢]([^」｣\n]{2,100})[」｣]\s*\(이하\s*[“"「｢]([^”"」｣]{1,20})[”"」｣]',text or ''):names[m[2]]=m[1]
        for entry in citation_refs(text,law_name,names):
            ref={k:entry[k] for k in ('law_name','article','paragraph','item','reference_text','start','end','resolution')}
            ref.update(origin_record_id=origin,depth=depth)
            key=ref_key(ref)
            # The input article is already available; a back-edge does not
            # replace the user's proposed article with an official old one.
            if (key[0],key[1])==root_key:
                edges.append({**ref,'status':'input_source','to_record_id':'input'});continue
            edges.append(ref)
            if key not in discovered:discovered[key]=ref
        for entry in annex_references(text,law_name,names):
            entry.update(origin_record_id=origin,depth=depth)
            edges.append(entry)
            discovered.setdefault(ref_key(entry),entry)
    root_aliases={a['alias']:a['law_name'] for a in hints.get('alias_definitions',[])}
    for text in [amendment.old_text,amendment.new_text,context.get('related_old_text',''),context.get('related_new_text','')]:scan(text,own,'input',1,root_aliases)
    def pending():return [r for k,r in discovered.items() if r['law_name'] and k not in blocked and not covering_source(r,sources)]
    while steps<limits['actions']:
        check()
        for doc in sources:
            if doc['record_id'] not in scanned:
                scan(doc['original_excerpt'],doc['law_name'],doc['record_id'],doc['reference_depth']+1)
                scanned.add(doc['record_id'])
        todo=pending();unknown=[r for r in discovered.values() if not r['law_name']]
        if time.monotonic()-start>=limits['seconds']:stop='time_limit';notes.append('참조 법령 탐색 시간 한도에 도달했습니다. 미확인 참조를 남깁니다.');break
        if len(sources)>=limits['articles'] and todo:stop='article_limit';notes.append('참조 법령 조문 수 한도에 도달했습니다. 미확인 참조를 남깁니다.');break
        # All discovered citations are resolved (or explicitly blocked). Do not
        # spend another model inference just to choose the finish action.
        if not todo and not unknown:
            finished=True;stop='closure'
            trace.append({'tool':'finish','purpose':'참조 조회 완료','outcome':'finished','selected_by':'automatic'})
            break
        action=None
        if todo:
            ref=todo[0]
            matches={}
            for candidate in candidates.values():
                if candidate_matches(candidate,ref['law_name']) and candidate.get('name_match') in {'exact','alias'}:
                    matches[(candidate['law_id'],candidate['mst'])]=candidate
            if len(matches)==1:
                candidate=next(iter(matches.values()))
                action=SimpleNamespace(action='read_annex',law_ref=candidate['law_ref'],article=ref['article'],paragraph='',annex_section=ref.get('item',''),purpose='참조한 별표의 공식 첨부 본문을 직접 조회') if ref.get('reference_kind')=='annex' else LawAction(action='read_article',law_ref=candidate['law_ref'],article=ref['article'],
                    paragraph=ref.get('paragraph','') if ref_key(ref) in prefer_paragraph else '',
                    purpose='명확한 인용 조문을 직접 조회')
            elif ref.get('reference_kind')=='annex' and len(matches)>1:
                blocked[ref_key(ref)]='같은 이름의 별표 법령 후보가 여러 개여서 판본을 하나로 확인하지 못했습니다.';continue
            elif ref.get('reference_kind')=='annex' and ref['law_name'].strip() not in getattr(client,'annex_search_cache',{}):
                action=LawAction(action='search_law',query=ref['law_name'],purpose='별표가 속한 법령·고시의 정식 명칭을 검색')
            elif not matches and ref['law_name'].strip() not in client.search_cache:
                action=LawAction(action='search_law',query=ref['law_name'],purpose='명시된 법령명을 직접 검색')
            elif not matches:
                # A previous article in this run may already have searched it.
                cached=client.search_cache[ref['law_name'].strip()]
                candidates.update({r['law_ref']:r for r in cached})
                if any(candidate_matches(c,ref['law_name']) and c.get('name_match') in {'exact','alias'} for c in cached):
                    continue
                blocked[ref_key(ref)]='정확한 법령명·기준일 판본을 찾지 못했습니다.'
                continue
        automatic=action is not None
        window=todo[:6]
        visible=[c for c in candidates.values() if any(candidate_matches(c,r['law_name']) for r in window)]
        if not window:visible=list(candidates.values())[-6:]
        focus=[d for d in sources if any(r['origin_record_id']==d['record_id'] for r in window)]
        if last_doc and not any(d['record_id']==last_doc['record_id'] for d in focus):focus.append(last_doc)
        # Large archives stay outside the prompt; each newly read source is
        # observed and scanned, and only the current frontier is presented.
        focused=context_sources(focus[-2:],limits['context_chars'])
        report('retrieving',article_id=amendment.article_id,reference_fetched=len(sources),reference_pending=len(todo),
            detail=f'참조를 따라 확인하고 있습니다. · 원문 {len(sources)}개 · 대기 {len(todo)}개 · 도구 {steps}/{limits["actions"]}회')
        payload={'task':'원문에 명시된 인용 조문을 빠짐없이 따라 읽어라. 새로 읽은 조문에 다른 조문 인용이 있으면 대기 목록에 추가된다. '
                 'pending_references가 남아 있으면 finish하지 말고 검색 또는 조문 읽기를 선택하라. 이미 확보한 같은 판본·조문은 재조회하지 않는다. '
                 '새 참조가 없으면 finish하라. API의 현행 원문으로 사용자 제공 개정안을 대체하지 않는다. 내부 사고 과정을 쓰지 않는다.',
            'tools':{'search_law':{'query':'법령명만'},'read_article':{'law_ref':'검색 결과 ID','article':'제N조','paragraph':'전체 조는 빈 문자열; 긴 조문은 인용한 항'},'finish':'새 미확인 참조가 없으면 종료'},
            'amendment':amendment.model_dump(exclude={'original_opinion'}),'context':context,'reference_hints':hints,'version_context':version,
            'pending_references':window,'additional_reference_hints':[r for r in window if r['origin_record_id']!='input'],
            'unresolved_names':unknown[:4],'candidates':visible,'law_documents':focused,'observations':trace[-6:],
            'reference_progress':{'fetched':len(sources),'pending':len(todo),'blocked':len(blocked)},'actions_remaining':limits['actions']-steps}
        if action is None:
            if planner_calls>=4:
                stop='planner_limit';notes.append('모호한 참조에 대한 AI 조회 선택 한도에 도달했습니다. 미확인 참조를 남깁니다.');break
            planner_calls+=1
            try:action=provider.complete(payload,LawAction)
            except ModelUnavailable as exc:stop='planner_error';notes.append('법령 조회 도구를 선택하는 AI 응답을 받지 못했습니다. '+str(exc));break
            signature=(action.action,action.query.strip(),action.law_ref,action.article,action.paragraph)
            if signature in model_actions:
                stop='repeated_action';notes.append('AI가 같은 조회를 반복하여 중단했습니다. 미확인 참조를 남깁니다.');break
            model_actions.add(signature)
        else:
            automatic_actions+=1
        steps+=1
        if action.action=='finish':
            if todo:
                trace.append({'tool':'finish','purpose':action.purpose,'outcome':'unresolved','message':'직접·간접 인용의 대기 목록이 남아 있어 종료하지 않았습니다.'});continue
            trace.append({'tool':'finish','purpose':action.purpose,'outcome':'finished'});finished=True;stop='closure';break
        args={'query':action.query.strip()} if action.action=='search_law' else {'law_ref':action.law_ref,'article':action.article,'paragraph':action.paragraph}
        entry={'tool':action.action,'arguments':args,'purpose':action.purpose,
               'selected_by':'automatic' if automatic else 'model'}
        try:
            if action.action=='search_law':
                was_cached=action.query.strip() in client.search_cache
                rows=client.search_annex_law(action.query) if any(r.get('reference_kind')=='annex' and law_key(r['law_name'])==law_key(action.query) for r in todo) else client.search(action.query)
                candidates.update({r['law_ref']:r for r in rows})
                entry.update(outcome='success',results=rows,cache_reused=was_cached)
                exact=[r for r in rows if r.get('name_match')!='unconfirmed']
                if not exact:
                    for r in todo:
                        if law_key(r['law_name'])==law_key(action.query):blocked[ref_key(r)]='정확한 법령명·기준일 판본을 찾지 못했습니다.'
            else:
                if action.law_ref not in candidates:raise LawAPIError('현재 조회의 실제 검색 결과에 있는 law_ref를 선택해 주세요.')
                label=action.article if action.action=='read_annex' else article_parts(action.article)[2];candidate=candidates[action.law_ref]
                targets=[r for r in todo if candidate_matches(candidate,r['law_name']) and r['article']==label]
                doc=client.read_annex(action.law_ref,action.article,action.annex_section) if action.action=='read_annex' else client.read_article(action.law_ref,action.article,action.paragraph)
                if sum(len(s['original_excerpt']) for s in sources)+len(doc['original_excerpt'])>limits['retrieval_chars']:
                    stop='source_limit';notes.append('참조 원문 보관량 한도에 도달했습니다. 미확인 참조를 남깁니다.');break
                existing=next((d for d in sources if (d.get('law_id'),d.get('mst'),d['effective_date'],d['article'])==(doc.get('law_id'),doc.get('mst'),doc['effective_date'],doc['article'])),None)
                if existing:last_doc=existing
                else:
                    last_doc={**doc,'reference_depth':min((r['depth'] for r in targets),default=1)}
                    sources.append(last_doc)
                notes.extend(doc.get('version_notes',[]))
                entry.update(outcome='success',record_id=last_doc['record_id'],law_name=doc['law_name'],article=doc['article'],cache_reused=existing is not None)
        except LawAPIError as exc:
            entry.update(outcome='error',message=str(exc))
            if action.action=='search_law':
                for r in todo:
                    if law_key(r['law_name'])==law_key(action.query):blocked[ref_key(r)]=str(exc)
            if action.action in {'read_article','read_annex'} and action.law_ref in candidates:
                candidate=candidates[action.law_ref]
                for r in todo:
                    if candidate_matches(candidate,r['law_name']) and r['article']==action.article:
                        if action.action=='read_annex' and r.get('item','')!=action.annex_section:continue
                        # A long full article may be retried as the cited
                        # paragraph. Other failures remain explicit blockers.
                        if not action.paragraph and r['paragraph'] and ('길어' in str(exc) or '한도' in str(exc)):
                            prefer_paragraph.add(ref_key(r));continue
                        blocked[ref_key(r)]=str(exc)
        trace.append(entry)
    if not stop:
        stop='action_limit';notes.append(f'참조 법령 도구 실행 한도({limits["actions"]}회)에 도달했습니다. 미확인 참조를 남깁니다.')
    # Scan the last fetched node even when a resource limit stopped planning.
    for doc in sources:
        if doc['record_id'] not in scanned:scan(doc['original_excerpt'],doc['law_name'],doc['record_id'],doc['reference_depth']+1)
    unresolved=[]
    for key,ref in discovered.items():
        if covering_source(ref,sources):continue
        unresolved.append({**ref,'error':blocked.get(key,'법령명을 확인하지 못했습니다.' if not ref['law_name'] else '아직 원문을 확보하지 못했습니다.')})
    for edge in edges:
        if edge.get('status')=='input_source':continue
        doc=covering_source(edge,sources)
        edge.update(status='resolved' if doc else 'unresolved',to_record_id=doc['record_id'] if doc else None)
    if unresolved:notes.append(f'직접·간접 인용 {len(unresolved)}개를 확인하지 못했습니다: '+', '.join((r['law_name'] or '법령명 미확인')+' '+r['article'] for r in unresolved[:12]))
    context_docs=context_sources(sources,limits['context_chars'])
    omitted=[d for d in sources if not any(c['record_id']==d['record_id'] and not c.get('context_excerpt_only') for c in context_docs)]
    if omitted:notes.append(f'참조 원문 {len(sources)}개는 보관했지만 최종 AI의 문맥 한도로 {len(omitted)}개 원문은 전부 전달하지 못했습니다. 필요한 근거가 빠졌는지 확인해야 합니다.')
    notes=list(dict.fromkeys(notes))
    complete=finished and not unresolved
    status=('complete' if complete and not notes else 'partial') if sources else 'failed' if (notes or candidates or discovered) else 'not_needed'
    if finished and unresolved:stop='unresolved_references'
    graph={'traversal_complete':complete,'stop_reason':stop,'fetched_articles':len(sources),'discovered_references':len(discovered),
        'unresolved_count':len(unresolved),'edges':edges,'context_record_ids':[d['record_id'] for d in context_docs],
        'context_omitted_articles':len(omitted),'limits':limits,'elapsed_seconds':round(time.monotonic()-start,3),
        'planner_calls':planner_calls,'automatic_actions':automatic_actions,
        'http_calls':client.http_calls-initial_http_calls,
        'article_response_cache_hits':getattr(client,'article_response_cache_hits',0)-initial_response_hits}
    return {'status':status,'sources':sources,'context_sources':context_docs,'trace':trace,'notes':notes,
        'version_context':version,'search_audit':client.search_audit,'unresolved_references':unresolved,'reference_graph':graph}
