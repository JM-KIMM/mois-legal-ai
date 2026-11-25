# LAWGO · 등록규제 인용 조문 조회
등록규제 목록 11,844건을 정비하는 업무에서 법령과 자치법규의 인용 표기가 제각각인 문제를 다뤘습니다. 이 숫자는 정비 대상 규모입니다.

**처리 흐름** 엑셀 읽기 → 법령명과 조·항·호 정규화 → 국가법령정보센터 및 ELIS 조회 → 결과 저장 → 실패 행 재검토.

- `xlsx_input.py`, `pipeline_core.py` — 목록 입력과 처리 단계.
- `llm_normalizer.py`, `LLM_PROMPT.txt` — 불규칙한 인용 표기 정리.
- `elis_client.py`, `matcher.py` — 조회 및 일치 여부 확인.
- `template_export.py`, `repair_failed.py` — 서식 출력과 실패 건 재처리.
- `web_app.py`, `web/`, `tests/` — 웹 인터페이스와 테스트.

원 배포본은 내장 라이브러리를 사용합니다. 이 저장소에는 편집 가능한 소스와 설정 예시를 수록했습니다. 공식 API 인증값은 각 실행 환경에서 설정해야 합니다.
