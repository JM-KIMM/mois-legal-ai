"""Authenticated cancellation endpoint and request operation identifiers."""
from urllib.parse import urlsplit,parse_qs
import json
import re
from local_app._server_original import *
from local_app import _server_original as original
from local_app.cancellation import request_operation

class Handler(original.Handler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path in {'/api/review-export','/api/synthesis'}:
            if not self.allowed():return
            args=parse_qs(urlsplit(self.path).query)
            try:
                if path=='/api/synthesis':
                    report_id=args.get('id',[None])[0]
                    ids=args.get('run_ids',[''])[0].split(',')
                    self.send(self.server.service.synthesis(report_id,ids));return
                fmt=args.get('format',['csv'])[0]
                if fmt=='csv':
                    from local_app.synthesis import raw_csv
                    payload=raw_csv(self.server.service,args.get('run_ids',[''])[0].split(','))
                    self.send_download(payload,'text/csv; charset=utf-8','review-before-synthesis.csv')
                elif fmt=='hwpx':
                    value=self.server.service.synthesis(args.get('id',[''])[0])
                    if value['status']!='complete':raise ValueError('종합 사유 작성을 완료한 뒤 한글 문서를 받을 수 있습니다.')
                    from pathlib import Path
                    payload=(Path(self.server.service.settings.data_dir)/'syntheses'/(value['id']+'.hwpx')).read_bytes()
                    self.send_download(payload,'application/hwp+zip','regulatory-review-'+value['id'][:8]+'.hwpx')
                else:raise ValueError('지원하지 않는 내보내기 형식입니다.')
            except (ValueError,KeyError,FileNotFoundError) as exc:self.send({'message':str(exc)},400)
            return
        if path.startswith('/api/runs/'):
            if not self.allowed():return
            run_id = path.removeprefix('/api/runs/')
            if not re.fullmatch('[0-9a-f]{32}',run_id):
                self.send({'message':'잘못된 검토 기록 번호입니다.'},400)
                return
            try:self.send(self.server.service.saved_result(run_id))
            except (ValueError,KeyError,FileNotFoundError):
                self.send({'message':'저장된 검토 기록을 찾지 못했습니다.'},404)
            return
        super().do_GET()

    def do_POST(self):
        if urlsplit(self.path).path == '/api/question':
            if not self.allowed():return
            self.send({'message':'질문 기능은 제거되었습니다.'},410)
            return
        if urlsplit(self.path).path in {'/api/law-api','/api/law-api/check'}:
            if not self.allowed():return
            context=request_operation.set(self.headers.get('X-LawJudge-Operation','')[:100])
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=4096:raise ValueError('법령 API 설정 요청 크기가 올바르지 않습니다.')
                data=json.loads(self.rfile.read(length))
                if not isinstance(data,dict):raise ValueError('법령 API 설정이 올바르지 않습니다.')
                if urlsplit(self.path).path.endswith('/check'):self.send(self.server.service.submit(self.server.service.check_law_api))
                else:self.send(self.server.service.set_law_api(data))
            except BusyError as exc:self.send({'message':str(exc)},409)
            except (ValueError,TypeError):self.send({'message':'법령 API 설정을 저장하지 못했습니다. 입력값을 확인해 주세요.'},400)
            finally:request_operation.reset(context)
            return
        if urlsplit(self.path).path=='/api/synthesize':
            if not self.allowed():return
            context=request_operation.set(self.headers.get('X-LawJudge-Operation','')[:100])
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=65536:raise ValueError('종합할 파일 목록이 올바르지 않습니다.')
                self.connection.settimeout(30)
                data=json.loads(self.rfile.read(length))
                if not isinstance(data,dict):raise ValueError('잘못된 종합 요청입니다.')
                from local_app.synthesis import run_ids
                run_ids(data.get('run_ids'))
                self.send(self.server.service.submit(self.server.service.synthesize,data))
            except BusyError as exc:self.send({'message':str(exc)},409)
            except (ValueError,TypeError) as exc:self.send({'message':str(exc)},400)
            finally:request_operation.reset(context)
            return
        if urlsplit(self.path).path == '/api/cancel':
            if not self.allowed():
                return
            try:
                length = int(self.headers.get('Content-Length','0'))
                if not 0 < length <= 4096:
                    raise ValueError('잘못된 중단 요청입니다.')
                data = json.loads(self.rfile.read(length))
                self.send(self.server.service.cancel(data.get('operation_id')))
            except (ValueError, TypeError):
                self.send({'message':'잘못된 중단 요청입니다.'},400)
            return
        operation = self.headers.get('X-LawJudge-Operation','')[:100]
        context = request_operation.set(operation)
        try:
            super().do_POST()
        finally:
            request_operation.reset(context)

    def send_download(self,payload,mime,filename):
        self.send_response(200)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(payload)))
        self.send_header('Content-Disposition','attachment; filename="'+filename+'"')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.end_headers();self.wfile.write(payload)

original.Handler = Handler

_original_close = LocalServer.close
def _close_with_assistant(self):
    with self.service.lock:operations=[control.operation for control in self.service.controls.values()]
    for operation in operations:self.service.cancel(operation)
    return _original_close(self)
LocalServer.close = _close_with_assistant
