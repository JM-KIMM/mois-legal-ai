
# Appended to analysis.workflow before two_agent_workflow.py. Links the regulation classifier (a BERT model
# trained on the 국가법령정보센터 규제 표시 of ~130k current articles, served by 규제분류/bert/serve_bert.py on this PC)
# to the regulation reviewer:
#   - the classifier reads the article text and returns a calibrated probability (never a 0/1 answer);
#   - probability below CLASSIFIER_LOW or at/above CLASSIFIER_HIGH ("decided band"): the classifier's answer is
#     given to the reviewer first, the reviewer finds the criteria that support or contradict it, and the final
#     is_regulation is the classifier's;
#   - in between: the reviewer is not told the probability (it anchored the reviewer in tests). A provision judged
#     as it stands is 미해당 when the probability is below CLASSIFIER_AGREE and the reviewer also says no, and
#     검토 필요 otherwise (probability and reviewer's answer side by side); in a current/proposed comparison the
#     reviewer's answer stands;
#   - a strengthening amendment the reviewer calls a regulation is never cleared by the classifier alone: held.
# When the classifier server is not running the review proceeds exactly as before.
import json as _cl_json
import os as _cl_os
import re as _cl_re
import threading as _cl_threading
import time as _cl_time

CLASSIFIER_URL = _cl_os.environ.get('LAWJUDGE_CLASSIFIER_URL', 'http://127.0.0.1:8765').rstrip('/')
CLASSIFIER_LOW = float(_cl_os.environ.get('LAWJUDGE_CLASSIFIER_LOW', '0.05'))
CLASSIFIER_HIGH = float(_cl_os.environ.get('LAWJUDGE_CLASSIFIER_HIGH', '0.7'))
CLASSIFIER_AGREE = float(_cl_os.environ.get('LAWJUDGE_CLASSIFIER_AGREE', '0.2'))
_CL_STATE = {'down_until': 0.0, 'waited': False, 'lock': _cl_threading.Lock()}
_CL_DELETED = _cl_re.compile(r'^\s*(제\s*\d+\s*조(\s*의\s*\d+)?)?[\s<〈\[(]*삭\s*제[\s>〉\])]*(<[^>]*>|〈[^〉]*〉|\([^)]*\))?\s*$')

CLASSIFIER_NOTE = '''

[분류모델 사전 의견]
classifier_opinion은 국가법령정보센터 현행 조문 약 13만 개의 '규제 등록 표시'로 학습한 문장 분류모델이 이 조문의 글만 읽고 낸 의견이다. 의견이 뚜렷한 조문에만 전달된다.
- probability: 이 조문이 규제로 등록된 조문일 확률(보정값). similar_articles_actual_rate: 비슷한 확률을 받은 검증 조문 가운데 실제로 규제로 등록된 비율. opinion: 그 확률이 가리키는 방향.
- 의견은 조문 전체(개정안이면 개정 후 조문 전체)에 대한 것이다. 신설·강화된 내용만 따로 본 것이 아니다.
- 이 모델은 판단기준서를 모른다. 글만 보므로 틀릴 수 있다.
- 순서: 먼저 조문과 판단기준서만으로 스스로 판단한다. 그 다음 사전 의견과 비교한다.
- 네 판단이 사전 의견과 다르면 조문을 다시 읽고, 사전 의견 쪽을 지지하는 판단기준서 항목과 네 판단 쪽을 지지하는 항목을 각각 찾아 비교한 뒤 결론을 정한다. 근거 없이 사전 의견을 따르지 않고, 근거 없이 무시하지도 않는다.
- classifier_check에 그 대조 결과를 쓴다. stance: agree(네 결론이 사전 의견과 같은 방향) / disagree(다른 방향) / not_decisive(네가 결론을 내리지 못함).
  for_opinion: 사전 의견 쪽을 지지하는 판단기준서 항목 번호와 이유 한 문장(없으면 '없음'). for_conclusion: 네 결론을 지지하는 판단기준서 항목 번호와 이유 한 문장.
- regulation_reason 등 다른 항목에는 분류모델이나 확률을 언급하지 않는다(화면에 따로 표시된다).'''

CLASSIFIER_BOTH_NOTE = '''

[양쪽 근거]
이번 입력에서는 is_regulation을 평소대로 스스로 판단한 뒤, 같은 질문(2번의 규제 여부 판정)에 대한 양쪽 근거를 both_sides에 함께 적는다. 담당자가 두 판단을 나란히 놓고 비교한다.
- both_sides.non_regulation: 행정규제가 아니라고 본다면 내세울 가장 강한 근거. reason은 결론부터 1~2문장(100자 안팎), section은 그 근거가 되는 판단기준서 항목 번호(예: 1-3-1.). non_target_type은 그렇게 볼 때 3번의 비대상 유형 가운데 가장 가까운 유형 번호(맞는 유형이 없으면 0), non_target_type_reason은 그 유형으로 본 이유 한 문장(0이면 빈 문자열).
- both_sides.regulation: 행정규제라고 본다면 내세울 가장 강한 근거. reason은 결론부터 1~2문장(100자 안팎), section은 그 근거가 되는 판단기준서 항목 번호.
- 양쪽 모두 조문 원문과 판단기준서에 실제로 있는 내용만 쓴다. 한쪽을 뒷받침할 내용이 조문과 기준서에 없으면 reason에 '뒷받침할 근거를 찾지 못했습니다.'라고 쓰고 section은 빈 문자열로 둔다.
- both_sides를 쓴다고 is_regulation, regulation_reason, non_target_type 등 다른 항목의 판단을 바꾸지 않는다.'''

def _cl_sides(review):
    """The reviewer's grounds for both answers, cleaned for the screen and the download (None when not asked)."""
    both = review.get('both_sides')
    if not isinstance(both, dict):
        return None
    def side(value):
        value = value if isinstance(value, dict) else {}
        return {'reason': str(value.get('reason') or '').strip(), 'section': str(value.get('section') or '').strip()}
    non, reg = side(both.get('non_regulation')), side(both.get('regulation'))
    raw = both.get('non_regulation') if isinstance(both.get('non_regulation'), dict) else {}
    try:
        kind = int(raw.get('non_target_type') or 0)
    except (TypeError, ValueError):
        kind = 0
    if kind in NON_TARGET_TYPES:
        non.update(non_target_type=kind, non_target_type_label=NON_TARGET_TYPES[kind],
                   non_target_type_reason=str(raw.get('non_target_type_reason') or '').strip())
    return {'non_regulation': non, 'regulation': reg}

def _cl_post(path, body, timeout):
    import httpx
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=3), trust_env=False) as client:
        response = client.post(CLASSIFIER_URL + path, json=body) if body is not None else client.get(CLASSIFIER_URL + path)
        response.raise_for_status()
        return response.json()

def _cl_score(law_name, title, text):
    """The classifier server's result for one article, or {'error': reason}."""
    import httpx
    if _cl_os.environ.get('LAWJUDGE_CLASSIFIER', '1') == '0':
        return {'error': '분류모델 연결이 꺼져 있습니다.', 'unavailable': True}
    with _CL_STATE['lock']:
        if _cl_time.monotonic() < _CL_STATE['down_until']:
            return {'error': '분류모델 서버에 연결하지 못했습니다.', 'unavailable': True}
        try:
            try:
                _cl_post('/health', None, 5)
            except httpx.HTTPError:
                # The server may still be loading the model right after the app starts: wait once.
                if _CL_STATE['waited']:
                    raise
                _CL_STATE['waited'] = True
                from local_app.cancellation import check
                for _ in range(15):
                    check()  # a cancelled review must not sit out the wait
                    _cl_time.sleep(3)
                    try:
                        _cl_post('/health', None, 5)
                        break
                    except httpx.HTTPError:
                        continue
                else:
                    raise
        except (httpx.HTTPError, ValueError):
            _CL_STATE['down_until'] = _cl_time.monotonic() + 120
            return {'error': '분류모델 서버에 연결하지 못했습니다.', 'unavailable': True}
    try:
        result = _cl_post('/score', {'items': [{'law': law_name or '', 'title': title or '', 'text': text}]}, 300)['results'][0]
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as error:
        return {'error': '분류모델 채점 요청이 실패했습니다: ' + (str(error) or type(error).__name__)[:120]}
    if not isinstance(result, dict) or ('error' not in result and not isinstance(result.get('prob'), (int, float))):
        return {'error': '분류모델 응답을 읽지 못했습니다.'}
    return result

def classifier_opinion(law_name, title, text, incomplete=False):
    """What the classifier says about one article text: {'status': 'scored', 'probability', 'band_rate', 'zone'}
    (zone 'low' / 'high' = decided band, 'mid' = not decided) or {'status': 'skipped' | 'unavailable', 'note'}."""
    text = str(text or '').strip()
    if not text or _CL_DELETED.match(text):
        return {'status': 'skipped', 'note': ''}  # nothing to read ("삭제"): the reviewer's rule applies
    if incomplete:
        return {'status': 'skipped', 'note': '개정안에 생략된 부분이 있어 분류모델을 적용하지 않았습니다.'}
    result = _cl_score(law_name, title, text)
    if 'error' in result:
        return {'status': 'unavailable' if result.get('unavailable') else 'skipped',
                'note': result['error'] + (' AI 심사관의 판단만 사용했습니다.' if result.get('unavailable') else '')}
    prob, band = float(result['prob']), result.get('band') or {}
    return {'status': 'scored', 'probability': prob, 'raw_score': result.get('score'), 'band_rate': band.get('rate'),
            'band': band, 'tokens': result.get('tokens'), 'law_info': result.get('meta'),
            'zone': 'low' if prob < CLASSIFIER_LOW else 'high' if prob >= CLASSIFIER_HIGH else 'mid',
            'thresholds': {'low': CLASSIFIER_LOW, 'agree': CLASSIFIER_AGREE, 'high': CLASSIFIER_HIGH}}

def classifier_decided(opinion):
    return opinion.get('status') == 'scored' and opinion.get('zone') in ('low', 'high')

def classifier_request(opinion, system, review_input, schema):
    """(system, review_input, schema) for the reviewer call: the opinion is passed only in the decided band."""
    if opinion.get('status') == 'scored' and opinion.get('zone') == 'mid':
        # Not decided by the classifier: the screen shows a "비규제로 보는 판단" and a "규제로 보는 판단" side by
        # side, so the reviewer writes the grounds for both (the probability itself is still not passed).
        side = lambda extra: {'type': 'object', 'additionalProperties': False, 'required': ['reason', 'section'] + list(extra),
                              'properties': dict({'reason': {'type': 'string'}, 'section': {'type': 'string'}}, **extra)}
        schema = dict(schema, properties=dict(schema['properties'], both_sides={
            'type': 'object', 'additionalProperties': False, 'required': ['non_regulation', 'regulation'],
            'properties': {'non_regulation': side({'non_target_type': schema['properties']['non_target_type'],
                                                   'non_target_type_reason': {'type': 'string'}}),
                           'regulation': side({})}}),
            required=list(schema['required']) + ['both_sides'])
        return system + CLASSIFIER_BOTH_NOTE, review_input, schema
    if not classifier_decided(opinion):
        return system, review_input, schema
    passed = {'probability': opinion['probability'], 'similar_articles_actual_rate': opinion.get('band_rate'),
              'opinion': '규제로 등록될 조문이 아님' if opinion['zone'] == 'low' else '규제로 등록될 조문임'}
    schema = dict(schema, properties=dict(schema['properties'], classifier_check={
        'type': 'object', 'additionalProperties': False, 'required': ['stance', 'for_opinion', 'for_conclusion'],
        'properties': {'stance': {'type': 'string', 'enum': ['agree', 'disagree', 'not_decisive']},
                       'for_opinion': {'type': 'string'}, 'for_conclusion': {'type': 'string'}}}),
        required=list(schema['required']) + ['classifier_check'])
    return system + CLASSIFIER_NOTE, dict(review_input, classifier_opinion=passed), schema

def _cl_percent(value):
    if value is None:
        return '?'
    value = float(value) * 100
    return ('%.1f' % value if 0 < value < 10 else '%.0f' % value) + '%'

def classifier_combine(review, opinion, direction, alone):
    """(review, link): the final is_regulation and a reason sentence, decided in code.
    direction is the reviewer's change direction; alone is True when one text is judged without a comparison."""
    link = dict(opinion, reviewer_answer=review.get('is_regulation'), final_answer=review.get('is_regulation'),
                applied=False, agreed=None, reviewer_check=review.get('classifier_check'))
    # The reviewer's 비대상 유형 is kept for the screen even when the final answer is held or overruled.
    try:
        kind = int(review.get('non_target_type') or 0)
    except (TypeError, ValueError):
        kind = 0
    if review.get('is_regulation') == 'no' and kind in NON_TARGET_TYPES:
        link.update(reviewer_non_target_type=kind, reviewer_non_target_type_label=NON_TARGET_TYPES[kind],
                    reviewer_non_target_type_reason=str(review.get('non_target_type_reason') or '').strip())
    sides = _cl_sides(review)
    if sides:
        link['both_sides'] = sides
    if opinion.get('status') != 'scored':
        if opinion.get('note'):
            review = dict(review, regulation_reason=(review.get('regulation_reason') or '').rstrip() + '\n[분류모델] ' + opinion['note'])
        return review, link
    answer, zone = review.get('is_regulation'), opinion['zone']
    numbers = '규제확률 %s(비슷한 확률을 받은 조문 중 실제 규제 %s)' % (_cl_percent(opinion['probability']), _cl_percent(opinion.get('band_rate')))
    names = {'yes': '행정규제 해당', 'no': '행정규제 미해당', 'uncertain': '판단 보류'}
    # A high probability says the whole article is a registered regulation; for a strengthening amendment the
    # question is whether the added content is one, so only the low side (no part is a regulation) applies there.
    # Between the two: below CLASSIFIER_AGREE a reviewer's "no" is confirmed (the two agree). Everything else in
    # between cannot be settled by either (the reviewer answers "yes" to nearly all of it): a provision judged as
    # it stands is marked 검토 필요 with the probability and the reviewer's answer side by side. In a comparison the
    # outcome rarely depends on this answer, so the reviewer's answer is kept there.
    leaning_low = zone == 'mid' and opinion['probability'] < CLASSIFIER_AGREE
    if zone == 'low' or (leaning_low and answer == 'no'):
        final = 'no'
    elif zone == 'high' and (alone or direction != 'strengthen'):
        final = 'yes'
    else:
        final = 'review' if alone else None
    if final == 'review':
        label = '규제확률 %s · AI 심사관: %s' % (_cl_percent(opinion['probability']), names.get(answer, '판단 보류'))
        line = ('[분류모델] ' + numbers + '이고 AI 심사관의 판단은 ' + names.get(answer, '판단 보류')
                + '입니다. 두 판단만으로는 확정할 수 없는 구간이어서 검토 필요로 표시했습니다.')
        link.update(final_answer='uncertain', review_needed=True, review_label=label)
        review = dict(review, is_regulation='uncertain', reviewer_is_regulation=answer, non_target_type=0,
                      missing_information=['[검토 필요] ' + label + ' — 확정할 수 없는 구간입니다. 조문을 직접 확인해 주세요.']
                                          + list(review.get('missing_information') or []))
        return dict(review, regulation_reason=line + '\nAI 심사관 의견: ' + (review.get('regulation_reason') or '').strip()), link
    if final == 'no' and answer == 'yes' and not alone and direction == 'strengthen':
        # Clearing a strengthening the reviewer calls a regulation would drop a review target on the classifier
        # alone (this path has no measured accuracy): hold it for the reviewer instead.
        label = '분류모델 규제확률 %s · AI 심사관: 행정규제 해당' % _cl_percent(opinion['probability'])
        line = ('[분류모델] ' + numbers + '로 낮지만 AI 심사관은 신설·강화된 내용을 행정규제로 판단했습니다. '
                '두 판단이 달라 판단 보류로 표시했습니다.')
        link.update(final_answer='uncertain', agreed=False, conflict_hold=True)
        review = dict(review, is_regulation='uncertain', reviewer_is_regulation=answer, non_target_type=0,
                      missing_information=['[분류모델과 판단 불일치] ' + label + ' — 규제심사 대상 여부를 직접 확인해 주세요.']
                                          + list(review.get('missing_information') or []))
        return dict(review, regulation_reason=line + '\nAI 심사관 의견: ' + (review.get('regulation_reason') or '').strip()), link
    if final is None and zone == 'high' and answer == 'yes':
        line = '[분류모델] ' + numbers + '로 AI 심사관의 판단과 같습니다.'
        link['agreed'] = True
    elif final is None:
        line = '[분류모델] ' + numbers + ('. 개정 후 조문 전체에 대한 값이라 신설·강화된 내용의 판단에는 적용하지 않고 AI 심사관의 판단을 사용했습니다.'
                                       if zone == 'high' else '. 확정 구간이 아니어서 AI 심사관의 판단을 사용했습니다.')
        if zone == 'high':
            link['agreed'] = answer == 'yes'
    else:
        link.update(applied=True, agreed=answer == final, final_answer=final)
        if answer == final:
            line = '[분류모델] ' + numbers + '로 AI 심사관의 판단과 같습니다.'
        else:
            check = review.get('classifier_check') or {}
            line = ('[분류모델] ' + numbers + '로 ' + names[final] + '으로 확정했습니다. AI 심사관의 판단('
                    + names.get(answer, '판단 보류') + ')과 다르므로 담당자 확인을 권합니다.'
                    + (' 분류모델 쪽 근거: ' + check['for_opinion'] if str(check.get('for_opinion') or '').strip() not in ('', '없음') else ''))
            review = dict(review, is_regulation=final, reviewer_is_regulation=answer)
            if final == 'yes':
                review['non_target_type'] = 0
            # The reviewer's reason argues the other way: lead with the decision, then its opinion.
            return dict(review, regulation_reason=line + '\nAI 심사관 의견: ' + (review.get('regulation_reason') or '').strip()), link
    review = dict(review, regulation_reason=(review.get('regulation_reason') or '').rstrip() + '\n' + line)
    return review, link
