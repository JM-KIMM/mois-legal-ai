"""LLM classification of regulation and change, with the supplied source text."""
import json
from pathlib import Path
import sys
import uuid
import re

from analysis._pipeline_original import Pipeline as OriginalPipeline
from analysis.provider import ModelUnavailable, PROMPT_VERSION
from analysis.law_api import LawClient
from analysis.law_agent import retrieve_law_context,reference_hints
from analysis.workflow import classify
from analysis.references import input_context,law_key
from core.models import Evidence, ModelJudgment, ReviewResult, SourceRecord

CHANGE_LABELS = {"new": "신설", "strengthened": "강화", "relaxed": "완화", "abolished": "폐지",
                 "unchanged": "변경 없음", "editorial": "문구 정비", "not_applicable": "해당 없음", "uncertain": "판단 보류"}


class Pipeline(OriginalPipeline):
    def _save(self, run_id, stages, results):
        from local_app.cancellation import current, check
        check()
        control = current.get()
        if control is None:
            return super()._save(run_id, stages, results)
        # Commit only after the entire job has succeeded. Cancelled partial
        # analyses never appear as completed history entries.
        control.pending_save = lambda: OriginalPipeline._save(self, run_id, stages, results)

    def _criteria(self, item):
        locations = []
        if getattr(sys, "frozen", False):
            locations.append(Path(sys._MEIPASS) / "local_app/criteria.json")
        else:
            locations.append(Path(__file__).resolve().parents[2] / "_internal/local_app/criteria.json")
        for location in locations:
            if location.is_file():
                record = SourceRecord.model_validate_json(location.read_text(encoding="utf-8"))
                if not any(r.record_id == record.record_id for r in self.store.records("criteria")):
                    self.store.replace_source(record.source_file, [record])
                return [Evidence(record_id=record.record_id, source_file=record.source_file,
                                 source_section=record.source_section, original_excerpt=record.text, kind="criteria")]
        query = " ".join(filter(None, [item.law_name, item.old_text, item.new_text]))
        return self.searcher.grouped(query, 3).get("criteria", [])

    def run(self, amendments, parsed_document=None):
        from local_app.cancellation import report
        total = len(amendments)
        report('reviewing',total_articles=total,completed_articles=0,
               detail='조문별 규제 여부와 변경 유형을 검토합니다.')
        run_id = uuid.uuid4().hex
        for item in amendments:
            if not item.document_context:
                item.document_context=input_context(item.law_name,item.article_id,item.old_text,item.new_text,
                    {'file':item.source_file,'section':item.source_section,'extraction_method':'direct_or_legacy_input'})
        stages = {"input": [a.model_dump() for a in amendments], "parsing": [], "alignment": [],
                  "semantic_comparison": [], "retrieval": [], "judgment": [], "generation": [],
                  "validation": [], "human_review": [], "law_retrieval": []}
        law_client=LawClient(self.provider.settings.data_dir)
        hints=reference_hints(amendments)
        results = []
        self._save(run_id, stages, results)
        for item in amendments:
            from local_app.cancellation import check
            check()
            report('reviewing',article_id=item.article_id,completed_articles=len(results),
                   detail='판단기준을 찾아 AI 검토와 근거 검증을 진행합니다.')
            evidence = self._criteria(item)
            related = []
            if re.search(r"\s\d+\.$", item.article_id):
                related = [a for a in amendments if a.article_id.split()[0] == item.article_id.split()[0]
                           and not re.search(r"\s\d+\.$", a.article_id)][:1]
            related_old = "\n".join(a.old_text or "" for a in related)
            related_new = "\n".join(a.new_text or "" for a in related)
            result = ReviewResult(law_name=item.law_name, article_id=item.article_id, article_title=item.article_title,
                                  old_text=item.old_text, new_text=item.new_text,
                                  change_summary="AI 판단을 완료하지 못했습니다.", reason="AI 판단을 완료하지 못했습니다.",
                                  prompt_version=PROMPT_VERSION)
            stages["alignment"].append({"article_id": item.article_id, "issues": item.matching_issues})
            stages["retrieval"].append({"article_id": item.article_id, "record_ids": [e.record_id for e in evidence]})
            context={"law_name":item.law_name,"related_old_text":related_old[:4000],
                     "related_new_text":related_new[:4000],"context_truncated":len(related_old)>4000 or len(related_new)>4000}
            supplied=[];supplied_chars=0;omitted=[]
            for ref in item.document_context.get('references',[]):
                if law_key(ref['law_name'])!=law_key(item.law_name):continue
                for other in amendments:
                    if other is item or other.article_id.split()[0]!=ref['article'] or any(v['article_id']==other.article_id for v in supplied):continue
                    size=len(other.old_text or '')+len(other.new_text or '')
                    if supplied_chars+size>4000:
                        omitted.append(other.article_id);continue
                    supplied.append({'law_name':other.law_name,'article_id':other.article_id,'old_text':other.old_text,'new_text':other.new_text,
                        'source_file':other.source_file,'source_section':other.source_section,'origin':'user_provided_amendment_not_official_api'})
                    supplied_chars+=size
            context['provided_reference_articles']=supplied
            context['omitted_provided_reference_articles']=list(dict.fromkeys(omitted))
            lookup=retrieve_law_context(self.provider,law_client,item,context,hints)
            if omitted:lookup['notes'].append('입력 파일의 관련 조문이 길어 전체 문맥을 전달하지 못했습니다: '+', '.join(dict.fromkeys(omitted)))
            result.document_context=item.document_context
            result.law_version_context=lookup.get('version_context',{})
            result.law_reference_graph=lookup.get('reference_graph',{})
            result.law_context_sources=lookup.get('context_sources',lookup['sources'])
            result.law_context_status=lookup['status'];result.law_sources=lookup['sources'];result.law_tool_trace=lookup['trace']
            stages['law_retrieval'].append({'article_id':item.article_id,**lookup})
            report('reviewing',detail='현행·개정안과 조회한 법령, 판단기준을 함께 읽고 근거를 검증합니다.')
            try:
                judgment,analysis = classify(self.provider,{
                    "task": "기준 문서에 따라 규제 여부와 규제의 신설·강화·완화·폐지·유지를 각각 판단하고, 정확한 기준 원문을 인용하여 각각 이유를 설명하라.",
                    "amendment": item.model_dump(exclude={'original_opinion'}),
                    "context":context,
                    "law_documents":lookup.get('context_sources',lookup['sources']),
                    "law_lookup":{'status':lookup['status'],'notes':lookup['notes'],'version_context':lookup.get('version_context',{}),
                        'unresolved_references':lookup.get('unresolved_references',[])},
                    "documents": [e.model_dump() for e in evidence],
                })
                result.norm_analysis=analysis.model_dump()
                result.final_affair=judgment.final_affair
                result.norm_analysis['affair_analysis']=analysis._affair_analysis
                result.assessment_basis='proposed_regulatory_relationship'
                result.review_scope=judgment.review_scope
                stages['semantic_comparison'].append({'article_id':item.article_id,'method':'LLM Institutional Grammar','analysis':result.norm_analysis})
                stages['retrieval'][-1]['criteria_chunks']=analysis._retrieval_audit
                result.is_administrative_regulation = judgment.is_administrative_regulation
                result.change_type = judgment.change_type
                result.obligation_target = judgment.obligation_target
                result.citizen_effect = judgment.citizen_effect
                result.before_obligation = judgment.before_obligation
                result.after_obligation = judgment.after_obligation
                result.regulation_reason = judgment.regulation_reason
                result.change_reason = judgment.change_reason
                result.reason = judgment.regulation_reason + "\n" + judgment.change_reason
                result.change_summary = judgment.change_reason
                seen = set()
                result.criteria_citations = []
                for citation in judgment.criteria_citations:
                    key = (citation.record_id, citation.quote)
                    if key not in seen:
                        result.criteria_citations.append(citation)
                        seen.add(key)
                result.law_context_analysis=judgment.law_context_analysis
                result.law_citations=judgment.law_citations
                result.missing_information = list(dict.fromkeys(judgment.missing_information+lookup['notes']))
                result.missing_information.extend(item.document_context.get('quality_notes',[]))
                if analysis.input_status=='missing_before':result.missing_information.append('현재 원문이 없어 신설·강화·완화 등 변경 방향은 비교할 수 없습니다.')
                if analysis.input_status=='missing_after':result.missing_information.append('개정안 원문이 없어 변경 방향은 비교할 수 없습니다.')
                result.model = self.provider.settings.model
                # Keep old record metadata compatible; it does not classify the
                # regulation and is not requested from the LLM or shown in results.
                result.review_opinion = "needs_review"
                by_id = {e.record_id: e for e in evidence}
                for citation in result.criteria_citations:
                    original = by_id[citation.record_id]
                    result.evidence.append(Evidence(record_id=original.record_id, source_file=original.source_file,
                                                    source_section=citation.section, original_excerpt=citation.quote, kind="criteria"))
            except ModelUnavailable as exc:
                result.reason = str(exc)
                result.regulation_reason = "근거를 검증한 AI 판단을 완료하지 못했습니다. " + str(exc)
                result.change_reason = "규제의 변경 유형을 판단하지 못했습니다."
                result.missing_information = [str(exc)]+lookup['notes']
            label = {"yes": "규제", "no": "비규제", "uncertain": "판단 보류"}[result.is_administrative_regulation]
            result.draft = f"규제 여부: {label}\n변경 유형: {CHANGE_LABELS[result.change_type]}\n판단 이유: {result.reason}"
            for c in result.criteria_citations:
                result.draft += f"\n근거 {c.section}: {c.quote}\n적용 이유: {c.application}"
            if result.law_context_analysis:result.draft+='\n상위·관련 법령 검토: '+result.law_context_analysis
            for c in result.law_citations:
                doc=next(d for d in result.law_sources if d['record_id']==c.record_id)
                result.draft+=f"\n법령 근거 {doc['law_name']} {doc['article']} (시행 {doc['effective_date']}): {c.quote}\n적용 이유: {c.application}"
            results.append(result)
            stages["judgment"].append(result.model_dump())
            stages["generation"].append({"article_id": result.article_id, "draft": result.draft})
            stages["validation"].append({"issues": [] if result.model != "not_connected" else result.missing_information})
            stages["human_review"].append({"article_id": result.article_id, "status": "pending", "human_comment": ""})
            self._save(run_id, stages, results)
            report('reviewing',completed_articles=len(results),
                   unavailable_articles=sum(r.model == 'not_connected' for r in results))
        return run_id, results, stages
