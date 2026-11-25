"""FeatLLM 규칙 추출 (논문 3.1 + 3.2 의 파싱 단계).

    python featllm/generate_rules.py --tag base_v1 --trials 20
    python featllm/generate_rules.py --tag v2_hints --feature-set v2 --hints --shots 32

trial 하나 =
  1) 피처 배깅(컬럼을 --feats 개씩 무작위 묶음) + 샘플 배깅(클래스 균형 --shots 개, 순서 섞기)
  2) 규칙 추출 프롬프트 (templates/ask_llm.txt) -> 클래스별 조건 --conds 개
  3) 클래스별 파싱 프롬프트 (templates/ask_for_function.txt, temperature 0) -> 파이썬 함수
결과는 rules/<tag>/trial_k.json. LLM 은 프로젝트 루트 .env 의 비즈라우터 설정을 쓴다.
논문 기본값: 조건 10개, 예시 16개(클래스당 8), 컬럼 10개씩, temperature 0.5, 앙상블 20.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common import ROOT
from rules_io import CLASSES, run_function
from tabular import FEATURE_SETS, describe, load_table, make_hints, serialize

HERE = Path(__file__).resolve().parent
RULE_DIR = HERE / "rules"
TASK = ("Is this article of a Korean statute a registered regulation (규제) under the Framework Act on "
        "Administrative Regulations, i.e. a provision by which the State or a local government restricts "
        "the rights of, or imposes obligations on, citizens or businesses? Yes or no?")
HINT_NOTE = ("Note: in the full data about 17% of articles are 'yes'. The [training-data statistics] lines "
             "summarise many more articles than the examples; use them to choose informative categories and "
             "thresholds.\n\n")


def load_env() -> dict:
    env = {}
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.strip().split("=", 1)
                env[k] = v
    for k in ("BIZROUTER_API_KEY", "BIZROUTER_BASE_URL", "FEATLLM_MODEL"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    env.setdefault("BIZROUTER_BASE_URL", "https://api.bizrouter.ai/v1")
    env.setdefault("FEATLLM_MODEL", "openai/gpt-6-luna")
    if not env.get("BIZROUTER_API_KEY"):
        raise SystemExit("BIZROUTER_API_KEY 가 없습니다 (.env 확인).")
    return env


_NO_TEMPERATURE = False  # 모델이 temperature 를 받지 않으면 True 로 바뀐다


def chat(env: dict, prompt: str, temperature: float, retries: int = 4) -> str:
    global _NO_TEMPERATURE
    for attempt in range(retries):
        body = {"model": env["FEATLLM_MODEL"], "messages": [{"role": "user", "content": prompt}]}
        if not _NO_TEMPERATURE:
            body["temperature"] = temperature
        req = urllib.request.Request(
            env["BIZROUTER_BASE_URL"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + env["BIZROUTER_API_KEY"],
                     "Content-Type": "application/json", "User-Agent": "featllm-client/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                return json.loads(r.read().decode("utf-8"))["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:400]
            if e.code == 400 and "temperature" in detail and not _NO_TEMPERATURE:
                print("  (모델이 temperature 를 지원하지 않아 빼고 호출합니다)")
                _NO_TEMPERATURE = True
                continue
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(5 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {e.code}: {detail}")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == retries - 1:
                raise RuntimeError(repr(e))
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("LLM 호출 실패")


def feature_subsets(cols_all: list[str], n_trials: int, per: int, rng: random.Random) -> list[list[str]]:
    """피처 배깅: 컬럼을 섞어 per 개씩 나눈 묶음을 trial 수만큼 만든다 (per=0 이면 전체 사용)."""
    if per <= 0 or len(cols_all) <= per:
        return [list(cols_all)] * n_trials
    cols, subsets = list(cols_all), []
    while len(subsets) < n_trials:
        rng.shuffle(cols)
        subsets += [sorted(cols[i * per:(i + 1) * per], key=cols_all.index) for i in range(len(cols) // per)]
    return subsets[:n_trials]


def split_conditions(answer: str) -> dict[str, str]:
    """응답의 Step 2 에서 클래스별 조건 목록을 떼어낸다."""
    out = {}
    for cls in CLASSES:
        m = re.search(r"conditions for class\s*[\"“”'‘’`*]*" + cls + r"[\"“”'‘’`*]*\s*:?\s*\**\s*\n(.*?)"
                      r"(?=\n[^\n]*conditions for class|\Z)", answer, flags=re.S | re.I)
        conds = [ln.strip() for ln in (m.group(1) if m else "").splitlines() if ln.strip().startswith(("-", "*", "•"))]
        if len(conds) < 3:
            raise ValueError(f"class '{cls}' 의 조건을 찾지 못했습니다.")
        out[cls] = "\n".join(conds)
    return out


def extract_function(answer: str) -> str:
    m = re.search(r"<start>(.*?)<end>", answer, flags=re.S)
    code = m.group(1) if m else answer
    code = re.sub(r"```(?:python)?", "", code).strip("\n")
    return code.strip() + "\n"


def run_trial(k: int, cols: list[str], env: dict, df, table, sample, cfg) -> str:
    out = cfg.rule_dir / f"trial_{k}.json"
    ask_t = (HERE / "templates" / "ask_llm.txt").read_text(encoding="utf-8")
    fn_t = (HERE / "templates" / "ask_for_function.txt").read_text(encoding="utf-8")
    tr = df.index[df.split == "train"]
    fmt = "\n\n".join(f"{cfg.conds} different conditions for class \"{c}\":\n- [Condition]\n..." for c in CLASSES)
    feat_desc = describe(cols, cfg.hint_map)
    last = ""
    for attempt in range(cfg.max_try):
        rng = random.Random(1000 * k + attempt)
        per = cfg.shots // len(CLASSES)
        shots = [i for y in (0, 1) for i in rng.sample(list(tr[df.y[tr] == y]), per)]
        rng.shuffle(shots)
        examples = "\n".join(serialize(table.loc[i], cols, CLASSES[int(df.y[i])]) for i in shots)
        prompt = (ask_t.replace("[TASK]", TASK).replace("[FEATURES]", feat_desc).replace("[NUM]", str(cfg.conds))
                  .replace("[EXAMPLES]", examples).replace("[FORMAT]", fmt))
        if cfg.hint_map:
            prompt = prompt.replace("Let's first understand", HINT_NOTE + "Let's first understand")
        try:
            answer = chat(env, prompt, temperature=cfg.temperature)
            conds = split_conditions(answer)
            funcs, names = {}, {}
            for c in CLASSES:
                p = (fn_t.replace("[NAME]", f"extracting_features_{c}").replace("[FEATURES]", describe(cols))
                     .replace("[CONDITIONS]", conds[c]))
                funcs[c] = extract_function(chat(env, p, temperature=0))
                _, names[c] = run_function(funcs[c], sample)  # 실행 검증
        except Exception as e:  # noqa: BLE001 - 실패한 trial 은 새 샘플로 다시 시도
            last = f"{type(e).__name__}: {e}"
            continue
        out.write_text(json.dumps({
            "trial": k, "model": env["FEATLLM_MODEL"], "features": cols, "shots": [int(i) for i in shots],
            "config": {"feature_set": cfg.feature_set, "shots": cfg.shots, "feats": cfg.feats, "conds": cfg.conds,
                       "hints": bool(cfg.hint_map), "temperature": cfg.temperature},
            "prompt": prompt, "answer": answer, "conditions": conds, "functions": funcs, "rule_names": names,
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        return f"trial {k}: 저장 (no {len(names['no'])}개, yes {len(names['yes'])}개 규칙, 시도 {attempt + 1})"
    return f"trial {k}: 실패 - {last[:200]}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="base_v1", help="규칙 저장 폴더 이름 (rules/<tag>/)")
    ap.add_argument("--feature-set", default="v1", choices=list(FEATURE_SETS))
    ap.add_argument("--trials", type=int, default=20, help="앙상블 수 (논문 기본 20)")
    ap.add_argument("--shots", type=int, default=16, help="프롬프트 하나에 넣는 예시 수 (클래스 균형)")
    ap.add_argument("--feats", type=int, default=10, help="프롬프트 하나에 넣는 컬럼 수 (0 = 전체)")
    ap.add_argument("--conds", type=int, default=10, help="클래스당 조건 수")
    ap.add_argument("--hints", action="store_true", help="컬럼별 학습 데이터 통계를 프롬프트에 덧붙임")
    ap.add_argument("--temperature", type=float, default=0.5)
    ap.add_argument("--force", action="store_true", help="이미 있는 trial 도 다시 생성")
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--max-try", type=int, default=3)
    cfg = ap.parse_args()

    env = load_env()
    cfg.rule_dir = RULE_DIR / cfg.tag
    cfg.rule_dir.mkdir(parents=True, exist_ok=True)
    df, table = load_table()
    cols_all = FEATURE_SETS[cfg.feature_set]
    tr = df.split == "train"
    cfg.hint_map = make_hints(table[tr], df.y[tr], cols_all) if cfg.hints else None
    sample = table.sample(2000, random_state=0)
    subsets = feature_subsets(cols_all, cfg.trials, cfg.feats, random.Random(0))
    todo = [k for k in range(cfg.trials) if cfg.force or not (cfg.rule_dir / f"trial_{k}.json").exists()]
    print(f"[{cfg.tag}] {env['FEATLLM_MODEL']} 로 trial {len(todo)}개 생성 (trial 당 호출 3회)")
    with ThreadPoolExecutor(cfg.workers) as ex:
        for msg in ex.map(lambda k: run_trial(k, subsets[k], env, df, table, sample, cfg), todo):
            print(msg, flush=True)


if __name__ == "__main__":
    main()
