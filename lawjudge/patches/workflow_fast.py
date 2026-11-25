"""Extract amendment facts once, then decide scope and change together."""
import copy
import time
from analysis.norms import retrieve_criteria, criteria_options, METHOD_VERSION
from core.models import ModelNormAnalysis, ModelDecision
from local_app.cancellation import check, report


def classify(provider, payload):
    started = time.monotonic()
    check()
    report('reviewing', detail='현행·개정안의 변경 사실을 읽고 있습니다.')
    original = payload['amendment']
    facts = {'amendment': {k:original.get(k) for k in ('law_name','article_id','old_text','new_text')},
             'context': copy.deepcopy(payload.get('context',{})),
             'task':'현행·개정안의 규율 대상, 의무·권한, 조건·예외와 변경 부분을 원문에서 추출하라. 줄표는 현행 상속으로 읽는다. 법령명만 보고 의무나 변경을 추정하지 않는다. 해당 조문이 시행일만 정하면 그 사실만 기록하고 기술기준이나 사업자 의무를 만들어내지 않는다.'}
    legal = {k:v for k,v in original.get('document_context',{}).items()
             if k in {'labelled_dates','quality_notes'} and v}
    if legal:facts['amendment']['document_context'] = legal
    # Reference-law bodies are needed by the legal judgment, not by extraction
    # of the user's old/new text. Keep them in the final request in full.
    analysis = provider.complete(facts, ModelNormAnalysis)
    query = ' '.join(str(original.get(k) or '') for k in ('law_name','old_text','new_text'))+' '+analysis.model_dump_json()
    documents, audit = retrieve_criteria(payload.get('documents',[]), query)
    analysis._retrieval_audit = audit
    check()
    report('reviewing', detail='원문과 판단기준으로 적용 범위·규제 여부·변경 유형을 함께 판단합니다.')
    final = dict(payload)
    final['amendment']=copy.deepcopy(original)
    final['amendment'].pop('original_opinion',None)
    final['amendment'].get('document_context',{}).get('source',{}).pop('formatting',None)
    final['documents'] = documents
    final['norm_analysis'] = analysis.model_dump()
    final['assessment_basis'] = 'proposed_regulatory_relationship'
    final['task'] = '개정안 원문에 남는 국민 대상 규제 여부와 현행 대비 변경 유형을 각각 판단하라. 현행 의무가 완전히 삭제되면 비규제(no) / 폐지(abolished)이다. 일부 부담만 줄고 의무가 남으면 규제(yes) / 완화(relaxed)이다. 현행에 규제가 있었다는 사실만으로 개정안에 yes를 주지 않는다. 명시적 삭제와 원문 미제공을 구별한다.'
    final['workflow_version'] = METHOD_VERSION+'-integrated-scope'
    final['criteria_options'] = criteria_options(audit)
    final['criteria_retrieval'] = [{k:a[k] for k in ('record_id','method','source_chars','selected_chars')} for a in audit]
    # Never anchor the final answer to an earlier, redundant classification.
    final.pop('affair_analysis',None)
    judgment = provider.complete(final, ModelDecision)
    analysis._affair_analysis = {
        'affair':'최종 판단에서 통합 검토', 'regulation':judgment.is_administrative_regulation,
        'reason':judgment.regulation_reason, 'status':'complete',
        'method':'source-grounded scope and change in one validated decision',
        'classification_calls':2, 'elapsed_seconds':round(time.monotonic()-started,3),
        'classification_stages':2,'call_count_kind':'logical_stages_excluding_retries','facts_forwarded':True,
        'assessment_basis':'proposed_regulatory_relationship',
    }
    return judgment, analysis
