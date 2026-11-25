"""Preserve completed article checkpoints when a review is interrupted."""
import copy
import uuid
import json
import re
import os
from urllib.parse import urlsplit
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from local_app._service_original import *
from local_app._service_original import Service as OriginalService
from local_app.cancellation import Control, Cancelled, current, request_operation, check, report

def local_autoconnect(settings):
    if os.environ.get('LAWJUDGE_LOCAL_AUTOCONNECT','1')!='1' or not settings.enabled:return False
    try:
        url=urlsplit(settings.base_url)
        return (url.scheme=='http' and url.hostname in {'127.0.0.1','localhost','::1'} and url.port==8000
                and url.path.rstrip('/')=='/v1' and not any((url.username,url.password,url.query,url.fragment)))
    except ValueError:return False

class Service(OriginalService):
    def __init__(self, settings):
        super().__init__(settings)
        self.local_auto_enabled=local_autoconnect(settings)
        if self.local_auto_enabled:self.consent=True
        self.controls = {}
        self.cancelled_operations = set()

    def config(self):
        value=super().config()
        value['local_auto_enabled']=self.local_auto_enabled
        from analysis.law_api import public_config,LawClient
        value['law_api']=public_config(self.settings.data_dir)
        value['features']={'annex_pdf':hasattr(LawClient,'read_annex')}
        from analysis.provider import CompatibleProvider
        value['features']['pipeline_facts_forwarded']='_unused_presentation_metadata' in CompatibleProvider.complete.__code__.co_consts
        return value

    def set_law_api(self,data):
        from analysis.law_api import save_config
        with self.lock:
            if self.busy:raise BusyError('진행 중인 검토가 끝난 뒤 법령 조회 설정을 변경해 주세요.')
            return save_config(self.settings.data_dir,data)

    def check_law_api(self):
        from analysis.law_api import check_connection
        report('retrieving',detail='국가법령정보 API 인증과 현행법령 목록 조회를 확인하고 있습니다.')
        return check_connection(self.settings.data_dir)

    def require_model(self):
        if not self.provider.available:
            raise ValueError('AI 검토를 시작하지 못했습니다. '+self.settings.connection_status(self.consent)+
                ' · 화면 상단에서 AI 검토를 켠 뒤 다시 시도해 주세요.')

    def manual(self,data):
        self.require_model()
        return super().manual(data)

    def realign(self,data):
        self.require_model()
        from ingestion.preprocess import group_existing_rows
        if isinstance(data.get('amendments'),list):
            data=dict(data,amendments=[row for _,row in group_existing_rows(data['amendments'])])
            if not data['amendments']:raise ValueError('별표 제목만 있고 다시 검토할 하위 조문 본문이 없습니다.')
        return super().realign(data)

    def submit(self, function, *args):
        if getattr(function,'__name__','')=='question':
            raise ValueError('질문 기능은 제거되었습니다.')
        operation = request_operation.get() or uuid.uuid4().hex
        with self.lock:
            if operation in self.cancelled_operations:
                job_id = uuid.uuid4().hex
                self.jobs[job_id] = {'status':'cancelled','message':'작업을 중단했습니다.'}
                return {'job_id':job_id}
            if self.busy:
                raise BusyError('다른 작업을 처리하고 있습니다. 중단이 끝난 뒤 다시 시도해 주세요.')
            self.busy = True
            job_id = uuid.uuid4().hex
            control = Control(operation)
            self.controls[job_id] = control
            self.jobs[job_id] = {'status':'running'}
            previous = copy.deepcopy(self.state)
        def work():
            context = current.set(control)
            try:
                check()
                value = function(*args)
                with control.lock:
                    check()
                    if control.pending_save:
                        report('saving',detail='검토 결과를 저장하고 있습니다.')
                        control.pending_save()
                    report('complete',detail='처리를 완료했습니다.')
                    result = {'status':'complete','value':value}
            except Cancelled:
                self.state.clear()
                self.state.update(previous)
                result = {'status':'cancelled','message':'작업을 중단했습니다.'}
                checkpoint = getattr(control, 'partial_run', None)
                if checkpoint:
                    try:
                        control.pending_save()
                        run_id, stages, results = checkpoint
                        from core.models import Amendment
                        self.state.update(run_id=run_id, stages=stages, results=results,
                            amendments=[Amendment.model_validate(a) for a in stages['input']],
                            analysis_filename=stages['input'][0].get('source_file','직접 입력'))
                        result['value'] = self.snapshot()
                        result['message'] = f'검토를 중단하고 완료된 조문 {len(results)}개를 저장했습니다.'
                    except Exception:
                        self.state.clear()
                        self.state.update(previous)
                        result = {'status':'error','message':'중단한 검토 결과를 저장하지 못했습니다. 저장 공간을 확인해 주세요.'}
            except Exception as exc:
                self.state.clear()
                self.state.update(previous)
                result = {'status':'error','message':str(exc) if isinstance(exc, ValueError)
                          else '처리하지 못했습니다. 파일과 저장 공간을 확인해 주세요.'}
            finally:
                current.reset(context)
                with self.lock:
                    result['progress'] = dict(control.progress)
                    self.jobs[job_id] = result
                    self.controls.pop(job_id, None)
                    self.busy = False
                    while len(self.jobs)>60:
                        self.jobs.pop(next(iter(self.jobs)))
        self.executor.submit(work)
        return {'job_id':job_id}

    def question(self, data):
        raise ValueError('질문 기능은 제거되었습니다.')

    def synthesize(self,data):
        from local_app.synthesis import synthesize
        return synthesize(self,data)

    def synthesis(self,report_id=None,ids=None):
        from local_app.synthesis import run_ids
        directory=Path(self.settings.data_dir)/'syntheses'
        if report_id:
            if not re.fullmatch('[0-9a-f]{32}',report_id):raise ValueError('종합 기록 번호가 올바르지 않습니다.')
            return json.loads((directory/(report_id+'.json')).read_text(encoding='utf-8'))
        wanted=set(run_ids(ids));matches=[]
        for path in directory.glob('*.json'):
            value=json.loads(path.read_text(encoding='utf-8'))
            if set(value['run_ids'])==wanted:matches.append(value)
        return max(matches,key=lambda item:item['created_at']) if matches else None

    def job(self, job_id):
        with self.lock:
            result = super().job(job_id)
            control = self.controls.get(job_id)
            if control:
                # Progress updates replace only simple immutable values; never
                # wait for a slow commit while holding the service lock.
                result['progress'] = dict(control.progress)
            return result

    def saved_result(self, run_id):
        stages, results = self.store.load_run(run_id)
        inputs = stages.get('input', [])
        from ingestion.preprocess import attach_saved_source_colors
        return attach_saved_source_colors({'run_id':run_id,'filename':inputs[0].get('source_file','검토 기록') if inputs else '검토 기록',
                'amendments':inputs,'results':[r.model_dump() if hasattr(r,'model_dump') else r for r in results],
                'completion':next(iter(stages.get('completion',[])),None)},self.settings.data_dir)

    def snapshot(self):
        value = super().snapshot()
        if value:
            value['completion'] = next(iter(self.state.get('stages',{}).get('completion',[])),None)
        from ingestion.preprocess import attach_saved_source_colors
        return attach_saved_source_colors(value,self.settings.data_dir)

    def history(self):
        values = []
        for run_id, date in self.store.list_runs():
            stages, results = self.store.load_run(run_id)
            completion = next(iter(stages.get('completion',[])),None)
            inputs = stages.get('input',[])
            if not results or (len(results) != len(inputs) and not completion):continue
            values.append({'run_id':run_id,'date':date,
                'filename':inputs[0].get('source_file','직접 입력') if inputs else '직접 입력',
                'count':len(results),'completion':completion})
        return values

    def restore(self, data):
        run_id = str(data['run_id'])
        stages, results = self.store.load_run(run_id)
        completion = next(iter(stages.get('completion',[])),None)
        if not completion or completion.get('status') not in {'interrupted','in_progress'}:
            return super().restore(data)
        if not results:raise ValueError('저장된 조문이 없습니다.')
        from core.models import Amendment
        clear_current(self.state)
        self.state.update(run_id=run_id, results=results, stages=stages,
            amendments=[Amendment.model_validate(a) for a in stages['input']],
            analysis_filename=stages['input'][0].get('source_file','직접 입력'))
        return self.snapshot()

    def cancel(self, operation):
        if not isinstance(operation, str) or not 1 <= len(operation) <= 100:
            raise ValueError('중단할 작업 식별자가 필요합니다.')
        with self.lock:
            self.cancelled_operations.add(operation)
            # Retain recent tombstones to catch uploads arriving after refresh.
            if len(self.cancelled_operations)>500:
                self.cancelled_operations = {operation} | {c.operation for c in self.controls.values()}
            controls = list(self.controls.items())
        job_id = None
        for key, control in controls:
            if control.operation == operation:
                job_id = key
                with control.lock:
                    control.event.set()
        return {'ok':True,'job_id':job_id}

    def upload(self, data, filename):
        self.require_model()
        report('extracting',filename=filename,detail='문서의 본문과 표를 추출하고 있습니다.')
        if not filename.lower().endswith(('.hwpx','.hwp')):
            return super().upload(data, filename)
        from ingestion.preprocess import prepare
        from ui.workflow import analyze_items
        document, items, artifact = prepare(data, filename, self.settings.data_dir)
        check()
        analyze_items(self.state, items, self.store, self.provider, self.settings, document, filename)
        check()
        value = self.snapshot()
        value['preprocessing'] = artifact
        return value
