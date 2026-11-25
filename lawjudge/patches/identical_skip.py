# Appended to analysis.pipeline (2026-11-19). An amendment whose current and proposed texts are the same
# (apart from spaces and line breaks) has nothing changed, so it is 규제심사 비대상 as it is: the law lookup,
# the classifier and the AI reviewer are all skipped for it. Provision lists (regulation_only) and proposed-only
# rows (proposed_only) are judged on one text and are never skipped.
import re as _id_re

IDENTICAL_VERSION = 'identical-text-skip-v1'
_ID_SPACE = _id_re.compile(r'\s+')


def identical_texts(item):
    """True for a current/proposed pair whose two texts are identical apart from whitespace."""
    get = (lambda key: item.get(key)) if isinstance(item, dict) else (lambda key: getattr(item, key, None))
    if (get('document_context') or {}).get('input_mode') in ('regulation_only', 'proposed_only'):
        return False
    old = _ID_SPACE.sub('', get('old_text') or '')
    return bool(old) and old == _ID_SPACE.sub('', get('new_text') or '')


_id_retrieve_law_context = retrieve_law_context
_id_classify = classify


def retrieve_law_context(provider, law_client, item, context, hints):
    if not identical_texts(item):
        return _id_retrieve_law_context(provider, law_client, item, context, hints)
    return {'status': 'not_requested', 'sources': [], 'context_sources': [], 'trace': [], 'notes': [],
            'version_context': {}, 'reference_graph': {}, 'unresolved_references': []}


def classify(provider, payload):
    original = payload.get('amendment') or {}
    if not identical_texts(original):
        return _id_classify(provider, payload)
    from local_app.cancellation import report
    from analysis.workflow import _TwoAgentAnalysis, _TwoAgentJudgment
    report('reviewing', detail='현행과 개정안이 같아 분류모델과 AI 검토 없이 규제심사 비대상으로 정리합니다.')
    verdict = '현행과 개정안 동일 → 규제심사 비대상'
    why = '현행과 개정안이 같아 바뀐 내용이 없으므로 규제의 신설·강화가 아닙니다. 분류모델과 AI 심사관 검토 없이 규제심사 비대상으로 정했습니다.'
    same = '띄어쓰기와 줄바꿈을 빼면 현행과 개정안이 글자 하나까지 같습니다.'
    regulation_reason = '[' + verdict + '] ' + why
    change_reason = '[변경 없음 · 원문 동일] ' + same
    judgment = _TwoAgentJudgment(
        is_administrative_regulation='uncertain', change_type='unchanged', review_scope='non_target',
        obligation_target='unclear', citizen_effect='unclear', before_obligation='', after_obligation='',
        change_reason=change_reason, regulation_reason=regulation_reason, criteria_citations=[], law_citations=[],
        law_context_analysis='', missing_information=[])
    analysis = _TwoAgentAnalysis({
        'workflow_version': IDENTICAL_VERSION, 'identical_text': True, 'input_mode': 'amendment',
        'direction': 'none', 'direction_label': '변경 없음 · 원문 동일', 'change_subtype': 'unchanged',
        'hold_reason': '', 'hold_kinds': [], 'non_target_type': 0, 'non_target_type_label': '', 'non_target_type_reason': '',
        'verdict': verdict, 'change_report': {'changes': [], 'not_comparable': [], 'uncertain': []},
        'classifier': {'status': 'skipped', 'reason': '현행과 개정안이 같아 분류모델을 거치지 않았습니다.'},
        'regulation_review': {'regulation_reason': why, 'change_reason': same},
        'change_analysis': {'direction': 'none', 'change_type': 'unchanged', 'change_reason': same},
        'input_status': 'paired',
    }, 'paired')
    analysis._affair_analysis = {'status': 'complete', 'method': 'identical current and proposed texts: no review',
                                 'regulation': 'uncertain', 'reason': regulation_reason, 'classification_calls': 0,
                                 'classification_stages': 0, 'elapsed_seconds': 0,
                                 'assessment_basis': 'proposed_regulatory_relationship', 'workflow_version': IDENTICAL_VERSION}
    return judgment, analysis
