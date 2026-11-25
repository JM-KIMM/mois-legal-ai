# Appended to local_app.service. The model runs through BizRouter (openai/gpt-6-luna) or the OpenAI API directly (gpt-6-luna);
# the user picks the connection with the toggle at the top of the page. The model is fixed to luna on both (2026-11-18).
# Each provider's API key is entered there and stored separately with Windows DPAPI.
# HTTPS is verified against certifi + the Windows certificate store (security-product roots).
import base64 as _ai_base64
import copy as _ai_copy
import dataclasses as _ai_dataclasses
import json as _ai_json
import re as _ai_re
from pathlib import Path as _AIPath
from urllib.parse import urlsplit as _ai_urlsplit
import httpx as _ai_httpx

def _ai_trust_windows_certificates():
    """Verify HTTPS against certifi AND the Windows certificate store.

    Security products (e.g. Somansa) re-sign HTTPS with a root CA that Windows trusts
    but the bundled certifi list does not, which made every HTTPS call fail."""
    import ssl
    import httpx._transports.default as transports
    if getattr(transports, '_lawjudge_windows_trust', False):
        return
    context = ssl.create_default_context()  # loads the Windows ROOT/CA stores
    try:
        import certifi
        context.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass
    original = transports.create_ssl_context
    def create_ssl_context(verify=True, cert=None, trust_env=True):
        return original(verify=context if verify is True else verify, cert=cert, trust_env=trust_env)
    transports.create_ssl_context = create_ssl_context
    transports._lawjudge_windows_trust = True

_ai_trust_windows_certificates()

BIZROUTER_BASE_URL = 'https://api.bizrouter.ai/v1'
BIZROUTER_MODEL = 'openai/gpt-6-luna'
# One model only (no choice on screen). A stored earlier choice (sol, terra) falls back to luna in _ai_model.
BIZROUTER_MODELS = (BIZROUTER_MODEL,)
OPENAI_BASE_URL = 'https://api.openai.com/v1'
OPENAI_MODEL = 'gpt-6-luna'
OPENAI_MODELS = (OPENAI_MODEL,)
# mode -> (screen name, API address, model, field holding the DPAPI-protected key)
AI_PROVIDERS = {
    'bizrouter': ('비즈라우터', BIZROUTER_BASE_URL, BIZROUTER_MODEL, 'api_key_dpapi'),
    'openai': ('OpenAI', OPENAI_BASE_URL, OPENAI_MODEL, 'openai_api_key_dpapi'),
}
_AI_MODES = tuple(AI_PROVIDERS)
_ai_active_mode = 'bizrouter'

def _ai_mode(value):
    # Older settings files say 'local'; the local model is no longer used, so they mean BizRouter.
    return value if value in AI_PROVIDERS else 'bizrouter'

def provider_label(mode=None):
    return AI_PROVIDERS[_ai_mode(mode or _ai_active_mode)][0]

def _ai_key_word(mode=None, particle=''):
    # BizRouter calls its key a token on screen; OpenAI calls it an API key.
    # particle '을' or '이' is written in the form that fits the word (키를/키가, 토큰을/토큰이).
    key = _ai_mode(mode or _ai_active_mode) == 'openai'
    return ('API 키' if key else 'API 토큰') + {'': '', '을': '를' if key else '을', '이': '가' if key else '이'}[particle]

def connection_problem(error):
    """Plain-language reason for a failed HTTPS connection."""
    name, text = provider_label(), str(error)
    if 'CERTIFICATE' in text.upper() or 'SSL' in text.upper():
        return (name + '와의 보안 연결(HTTPS 인증서)을 확인하지 못했습니다. 보안 프로그램의 인증서가 Windows에 등록돼 있는지 확인해 주세요. (' + text[:120] + ')')
    if isinstance(error, _ai_httpx.TimeoutException):
        return name + ' 응답 시간이 초과했습니다. 잠시 후 다시 시도해 주세요.'
    return name + ' 서버에 연결하지 못했습니다. 인터넷·프록시 연결을 확인해 주세요. (' + type(error).__name__ + ': ' + text[:120] + ')'

def token_rejected_message(token, status):
    token = str(token or '')
    if _ai_active_mode == 'openai':
        message = 'OpenAI가 API 키를 거부했습니다 (HTTP %d). platform.openai.com에서 발급한 API 키인지 확인해 주세요.' % status
        if not token.startswith('sk-'):
            message += " 입력한 키는 OpenAI 키 형식(sk-…)이 아닙니다. 비즈라우터 토큰이라면 상단에서 '비즈라우터'를 선택해 주세요."
        return message
    message = '비즈라우터가 API 토큰을 거부했습니다 (HTTP %d). bizrouter.ai에서 발급한 API 키인지 확인해 주세요.' % status
    if token.startswith(('sk-proj-', 'sk-svcacct-')):
        message += " 입력한 키는 OpenAI 플랫폼 키 형식(sk-proj-…)으로 보입니다. OpenAI 키라면 상단에서 'OpenAI'를 선택해 주세요."
    return message

def billing_problem(status):
    """Message for 402, or a 429 that persisted after retries (quota/credit or rate limit)."""
    if status == 402:
        return provider_label() + ' 잔액 또는 결제 상태를 확인해 주세요 (HTTP 402).'
    return provider_label() + ' 요청 한도를 초과했거나 사용 가능 금액(크레딧)이 부족합니다 (HTTP 429). 잠시 후 다시 시도하거나 결제 상태를 확인해 주세요.'

def _ai_dpapi(data, protect):
    import ctypes
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buffer = ctypes.create_string_buffer(data, len(data))
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    output = Blob()
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not function(ctypes.byref(source), None, None, None, None, 0x1, ctypes.byref(output)):
        raise ValueError('API 토큰을 이 PC 계정으로 보호하거나 읽지 못했습니다. 토큰을 다시 입력해 주세요.')
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(output.pbData, ctypes.c_void_p))

def _ai_config_path(data_dir):
    return _AIPath(data_dir) / 'ai-provider.json'

def _ai_load(data_dir):
    path = _ai_config_path(data_dir)
    try:
        value = _ai_json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    except (OSError, ValueError):
        value = {}
    value = value if isinstance(value, dict) else {}
    value['mode'] = _ai_mode(value.get('mode'))
    value.setdefault('base_url', BIZROUTER_BASE_URL)
    value.setdefault('model', BIZROUTER_MODEL)
    return value

def _ai_model(value, mode=None):
    mode = _ai_mode(mode or value.get('mode'))
    choices = {'openai': ('openai_model', OPENAI_MODELS), 'bizrouter': ('bizrouter_model', BIZROUTER_MODELS)}.get(mode)
    if choices:
        chosen = value.get(choices[0])
        return chosen if chosen in choices[1] else AI_PROVIDERS[mode][2]
    return AI_PROVIDERS[mode][2]

def _ai_token(value, mode=None):
    protected = value.get(AI_PROVIDERS[_ai_mode(mode or value.get('mode'))][3])
    if not protected:
        return ''
    try:
        return _ai_dpapi(_ai_base64.b64decode(protected), False).decode('utf-8')
    except (ValueError, OSError):
        return ''

def _ai_public(data_dir):
    value = _ai_load(data_dir)
    mode = value['mode']
    label, base_url, _, _ = AI_PROVIDERS[mode]
    model = _ai_model(value)
    token = _ai_token(value)
    return {'mode': mode, 'label': label, 'base_url': base_url, 'model': model,
            'key_configured': bool(token), 'key_hint': ('…' + token[-4:]) if len(token) >= 8 else '',
            'keys': {name: bool(_ai_token(value, name)) for name in AI_PROVIDERS},
            'providers': [{'mode': name, 'label': item[0], 'model': _ai_model(value, name)} for name, item in AI_PROVIDERS.items()],
            'openai_models': list(OPENAI_MODELS), 'openai_model': _ai_model(value, 'openai'),
            'bizrouter_models': list(BIZROUTER_MODELS), 'bizrouter_model': _ai_model(value, 'bizrouter'),
            'models': list(OPENAI_MODELS if mode == 'openai' else BIZROUTER_MODELS),
            'default_model': BIZROUTER_MODEL, 'default_base_url': BIZROUTER_BASE_URL}

def _ai_check_url(url):
    try:
        parts = _ai_urlsplit(url)
    except ValueError:
        parts = None
    if (parts is None or parts.scheme != 'https' or not parts.hostname or
            any((parts.username, parts.password, parts.query, parts.fragment))):
        raise ValueError('비즈라우터 API 주소는 인증정보·쿼리 없는 https 주소여야 합니다.')
    return url.rstrip('/')

def _ai_save(data_dir, data, require_key=True):
    if not isinstance(data, dict):
        raise ValueError('AI 연결 설정이 올바르지 않습니다.')
    value = _ai_load(data_dir)
    if 'mode' in data:
        if data['mode'] not in _AI_MODES:
            raise ValueError('AI 연결 방식이 올바르지 않습니다.')
        value['mode'] = data['mode']
    if data.get('openai_model') is not None:
        if data['openai_model'] not in OPENAI_MODELS:
            raise ValueError('OpenAI 모델은 ' + ', '.join(OPENAI_MODELS) + ' 중에서 선택해 주세요.')
        value['openai_model'] = data['openai_model']
    if data.get('bizrouter_model') is not None:
        if data['bizrouter_model'] not in BIZROUTER_MODELS:
            raise ValueError('비즈라우터 모델은 ' + ', '.join(BIZROUTER_MODELS) + ' 중에서 선택해 주세요.')
        value['bizrouter_model'] = data['bizrouter_model']
    if data.get('model') is not None:
        model = str(data['model']).strip()
        if not _ai_re.fullmatch(r'[A-Za-z0-9._:/@+-]{1,200}', model):
            raise ValueError('모델 이름을 확인해 주세요. 예: ' + BIZROUTER_MODEL)
        value['model'] = model
    if data.get('base_url'):
        value['base_url'] = _ai_check_url(str(data['base_url']).strip())
    key_field = AI_PROVIDERS[value['mode']][3]
    if data.get('clear_key'):
        value.pop(key_field, None)
    elif data.get('api_key'):
        token = data['api_key']
        if not isinstance(token, str) or not 8 <= len(token.strip()) <= 512 or any(ord(c) < 33 or ord(c) > 126 for c in token.strip()):
            raise ValueError('API 토큰 형식을 확인해 주세요.')
        value[key_field] = _ai_base64.b64encode(_ai_dpapi(token.strip().encode('utf-8'), True)).decode('ascii')
    if require_key and not _ai_token(value):
        raise ValueError(provider_label(value['mode']) + '를 사용하려면 ' + _ai_key_word(value['mode'], '을') + ' 입력해 주세요.')
    path = _ai_config_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(_ai_json.dumps(value, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)
    return value

class CompatTransport(_ai_httpx.BaseTransport):
    """Adapt the app's OpenAI-style requests to the remote model's accepted parameters.

    Fixes learned from a 400 response are reused for later requests."""
    TOKEN_FLOOR = 8000

    def __init__(self):
        self._inner = None
        self.fixes = set()

    @property
    def inner(self):
        if self._inner is None:
            self._inner = _ai_httpx.HTTPTransport()
        return self._inner

    @inner.setter
    def inner(self, value):
        self._inner = value

    def adjust(self, body):
        payload = _ai_copy.deepcopy(body)
        if 'max_tokens' in payload:
            budget = max(int(payload.pop('max_tokens') or 0), self.TOKEN_FLOOR)
            payload['max_tokens' if 'legacy_max_tokens' in self.fixes else 'max_completion_tokens'] = budget
        if 'no_temperature' in self.fixes:
            payload.pop('temperature', None)
        response_format = payload.get('response_format')
        if isinstance(response_format, dict) and response_format.get('type') == 'json_schema':
            if 'json_object' in self.fixes:
                schema = (response_format.get('json_schema') or {}).get('schema')
                payload['response_format'] = {'type': 'json_object'}
                rule = '\n응답은 아래 JSON 스키마를 따르는 JSON 객체 하나로만 작성하라.\n' + _ai_json.dumps(schema, ensure_ascii=False)
                messages = payload.get('messages') or []
                if messages and messages[0].get('role') == 'system' and isinstance(messages[0].get('content'), str):
                    messages[0] = dict(messages[0], content=messages[0]['content'] + rule)
                else:
                    messages.insert(0, {'role': 'system', 'content': rule})
                payload['messages'] = messages
            elif 'no_strict' in self.fixes:
                payload['response_format'] = _ai_copy.deepcopy(response_format)
                payload['response_format'].setdefault('json_schema', {})['strict'] = False
        return payload

    def learn(self, text):
        before = set(self.fixes)
        if 'max_completion_tokens' in text and 'legacy_max_tokens' not in self.fixes:
            self.fixes.add('legacy_max_tokens')
        elif 'temperature' in text:
            self.fixes.add('no_temperature')
        elif any(word in text for word in ('response_format', 'json_schema', 'schema', 'strict')):
            self.fixes.add('json_object' if 'no_strict' in self.fixes else 'no_strict')
        return self.fixes != before

    def handle_request(self, request):
        if request.method != 'POST' or not request.url.path.endswith('/chat/completions'):
            return self.inner.handle_request(request)
        try:
            body = _ai_json.loads(request.read())
        except ValueError:
            return self.inner.handle_request(request)
        headers = [(k, v) for k, v in request.headers.items() if k.lower() != 'content-length']
        for _ in range(4):
            content = _ai_json.dumps(self.adjust(body), ensure_ascii=False).encode('utf-8')
            response = self.inner.handle_request(_ai_httpx.Request(
                'POST', request.url, headers=headers, content=content, extensions=request.extensions))
            if response.status_code != 400:
                return response
            response.read()
            if not self.learn(response.text.lower()):
                return response
        return response

    def close(self):
        # Shared across requests; the provider's per-request client must not close it.
        pass

_ServiceBeforeAIProvider = Service

class Service(_ServiceBeforeAIProvider):
    """BizRouter (openai/gpt-6-luna) or the OpenAI API (gpt-6-luna), chosen by the user.
    The local model is no longer used."""
    def __init__(self, settings):
        super().__init__(settings)
        self.base_settings = self.settings
        self.ai_transport = CompatTransport()
        self.apply_ai_provider()

    def apply_ai_provider(self, consent=None):
        global _ai_active_mode
        value = _ai_load(self.base_settings.data_dir)
        mode = value['mode']
        _, base_url, _, _ = AI_PROVIDERS[mode]
        model = _ai_model(value)
        if hasattr(self, 'ai_mode') and (self.ai_mode, self.settings.model) != (mode, model):
            # Parameter fixes learned from one provider's or model's 400 replies do not carry over.
            self.ai_transport.fixes.clear()
        self.ai_mode = _ai_active_mode = mode
        token = _ai_token(value)
        self.settings = _ai_dataclasses.replace(self.base_settings, enabled=bool(token), base_url=base_url,
                                                model=model, api_key=token, allow_external=True)
        self.local_auto_enabled = False
        # Entering the key is the user's choice to send review text to the selected provider.
        self.consent = bool(token)

    @property
    def provider(self):
        from analysis.provider import CompatibleProvider
        return CompatibleProvider(self.settings, self.consent, transport=self.ai_transport)

    def require_model(self):
        if not self.settings.api_key:
            raise ValueError(provider_label(self.ai_mode) + ' ' + _ai_key_word(self.ai_mode, '을') + ' 먼저 입력해 주세요. 화면 상단의 입력칸에 넣고 Enter를 누르면 됩니다.')
        return super().require_model()

    def config(self):
        value = super().config()
        public = _ai_public(self.base_settings.data_dir)
        public.update(active=self.ai_mode)
        label, model = public['label'], public['model']
        value['ai_provider'] = public
        value['model'] = model
        value['connection_status'] = (label + ' · ' + model + ' 사용 (검토할 조문과 판단기준을 ' + label + '로 전송)'
                                      if public['key_configured'] else label + ' ' + _ai_key_word(self.ai_mode, '이') + ' 필요합니다.')
        return value

    def set_ai_provider(self, data):
        """{'mode': 'bizrouter'|'openai'} switches provider; {'openai_model': one of OPENAI_MODELS} / {'bizrouter_model': one of BIZROUTER_MODELS} picks that provider's model; 'api_key' / 'clear_key' apply to the
        selected provider (after the switch, if both are given). Model and address are fixed."""
        with self.lock:
            if self.busy:
                raise BusyError('진행 중인 검토가 끝난 뒤 AI 연결 방식이나 API 키·토큰을 변경해 주세요.')
            change = {}
            if 'mode' in data:
                change['mode'] = data['mode']
            for name in ('openai_model', 'bizrouter_model'):
                if data.get(name):
                    change[name] = data[name]
            if data.get('clear_key'):
                change['clear_key'] = True
            elif 'api_key' in data:
                change['api_key'] = data['api_key']
                if not change['api_key']:
                    raise ValueError(_ai_key_word(data.get('mode') or self.ai_mode, '을') + ' 입력해 주세요.')
            # Switching to a provider without a key yet is allowed; the page then asks for its key.
            _ai_save(self.base_settings.data_dir, change, require_key='api_key' in change)
            self.apply_ai_provider()
        return self.config()

    def check_ai_provider(self):
        name = provider_label(self.ai_mode)
        if not self.settings.api_key:
            raise ValueError(name + ' ' + _ai_key_word(self.ai_mode, '을') + ' 먼저 입력해 주세요.')
        report('retrieving', detail=name + ' API 인증과 모델 응답을 확인하고 있습니다.')
        settings = self.settings
        headers = {'Authorization': 'Bearer ' + settings.api_key, 'Content-Type': 'application/json'}
        body = {'model': settings.model, 'max_tokens': 64,
                'messages': [{'role': 'user', 'content': '연결 확인입니다. "확인"이라고만 답하세요.'}]}
        try:
            with _ai_httpx.Client(timeout=_ai_httpx.Timeout(60, connect=10), trust_env=False,
                                  follow_redirects=False, transport=self.ai_transport) as client:
                response = client.post(settings.base_url + '/chat/completions', headers=headers, json=body)
        except _ai_httpx.HTTPError as error:
            raise ValueError(connection_problem(error))
        if response.status_code in (401, 403):
            raise ValueError(token_rejected_message(settings.api_key, response.status_code))
        if response.status_code in (402, 429):
            raise ValueError(billing_problem(response.status_code))
        if response.status_code == 404:
            raise ValueError(name + '에서 모델 ' + settings.model + '을(를) 찾지 못했습니다 (HTTP 404). 이 API 키로 해당 모델을 사용할 수 있는지 확인해 주세요.')
        if response.status_code >= 400:
            detail = response.text[:300].replace(settings.api_key, '***')
            raise ValueError(name + ' 요청이 실패했습니다 (HTTP %d): %s' % (response.status_code, detail))
        try:
            data = response.json()
            answer = str(data['choices'][0]['message'].get('content') or '').strip()
            used = data.get('model') or settings.model
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ValueError(name + ' 응답 형식을 해석하지 못했습니다.')
        return {'ok': True, 'model': used,
                'message': name + ' 연결 확인 완료 · 모델 ' + str(used) + (' · 응답: ' + answer[:40] if answer else '')}
