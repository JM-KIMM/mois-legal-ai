# Appended to local_app.server. Settings endpoints for the AI provider (BizRouter or OpenAI API).
_HandlerBeforeAIProvider = Handler

class Handler(_HandlerBeforeAIProvider):
    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in {'/api/ai-provider', '/api/ai-provider/check'}:
            return super().do_POST()
        if not self.allowed():
            return
        context = request_operation.set(self.headers.get('X-LawJudge-Operation', '')[:100])
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 8192:
                raise ValueError('AI 연결 설정 요청 크기가 올바르지 않습니다.')
            try:
                data = json.loads(self.rfile.read(length))
            except ValueError:
                raise ValueError('AI 연결 설정 요청을 읽지 못했습니다.')
            if not isinstance(data, dict):
                raise ValueError('AI 연결 설정이 올바르지 않습니다.')
            if path.endswith('/check'):
                self.send(self.server.service.submit(self.server.service.check_ai_provider))
            else:
                self.send(self.server.service.set_ai_provider(data))
        except BusyError as exc:
            self.send({'message': str(exc)}, 409)
        except (ValueError, TypeError) as exc:
            self.send({'message': str(exc) if isinstance(exc, ValueError) else 'AI 연결 설정을 저장하지 못했습니다.'}, 400)
        finally:
            request_operation.reset(context)

original.Handler = Handler
