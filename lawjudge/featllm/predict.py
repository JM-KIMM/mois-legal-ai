"""학습된 FeatLLM 모델로 새 조문 CSV 에 규제확률(0~1)을 붙인다 (LLM 호출 없음).
규제확률은 '이 확률대 조문 중 실제 규제였던 비율'에 맞춰 보정한 값이다. 0/1 판정은 하지 않는다.

    python featllm/predict.py 입력.csv 출력.csv

입력 CSV 는 articles.csv 와 같은 컬럼명(법령명, 법령구분, 소관부처, 장절, 조문번호, 조문제목, 조문원문)을 쓴다.
조문원문만 필수이고 나머지는 없으면 빈 값으로 처리한다.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from common import _RE_HEAD, EXEMPT_KINDS, OUT_DIR, prepare
from rules_io import apply_trial, load_trial
import text_score
from tabular import TITLE_TE_PATH, build_table


def score(df_raw: pd.DataFrame, model_path: Path = OUT_DIR / "model.json") -> tuple[np.ndarray, float]:
    model = json.loads(Path(model_path).read_text(encoding="utf-8"))
    df = prepare(df_raw)
    # 학습에서 제외한 유형은 규칙으로 처리: 삭제·본문 없는 조문, 적용제외 기관 법령 -> 비규제 (점수 0)
    body = df["text"].str.replace(_RE_HEAD, "", regex=True)
    trivial = (body.str.match(r"^삭제\s*(<[^>]*>)?\s*$") | (body.str.len() < 5) | df["kind"].isin(EXEMPT_KINDS)).to_numpy()
    p = np.zeros(len(df))
    df = df[~trivial]  # 조문 위치·법령 단위 피처가 학습 때와 같도록, 제외 유형을 뺀 뒤 표를 만든다
    if len(df) == 0:
        return p, model["threshold"]
    te = json.loads(TITLE_TE_PATH.read_text(encoding="utf-8")) if TITLE_TE_PATH.exists() else None
    table = build_table(df, te)
    if text_score.MODEL_PATH.exists():
        table["text_score"] = text_score.score_new(df)
    probs, logit = [], np.full(len(df), model.get("bias", 0.0))
    for t in model["trials"]:
        z = apply_trial(load_trial(Path(model["rules_dir"]) / t["file"]), table)
        d = z["yes"] @ np.array(t["w_yes"]) - z["no"] @ np.array(t["w_no"])
        probs.append(1 / (1 + np.exp(-d)))
        if "joint_w_yes" in t:
            logit += z["yes"] @ np.array(t["joint_w_yes"]) - z["no"] @ np.array(t["joint_w_no"])
    raw = 1 / (1 + np.exp(-logit)) if model.get("combine") == "joint" else np.mean(probs, axis=0)
    cal = model.get("calibration")  # 점수 -> 보정된 확률 (train.py 가 val 로 맞춘 것)
    p[~trivial] = np.interp(raw, cal["x"], cal["y"]) if cal else raw
    return p, model["threshold"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("output")
    args = ap.parse_args()
    raw = pd.read_csv(args.input)
    if "조문원문" not in raw.columns:
        raise SystemExit("입력 CSV 에 '조문원문' 컬럼이 필요합니다.")
    p, _ = score(raw)
    raw["규제확률"] = p.round(4)
    raw.to_csv(args.output, index=False, encoding="utf-8-sig")
    bands = pd.cut(p, [-0.01, 0.1, 0.3, 0.5, 0.7, 1.0], labels=["0-10%", "10-30%", "30-50%", "50-70%", "70-100%"])
    print(f"{len(raw)}행 -> {args.output}")
    print("규제확률 분포: " + ", ".join(f"{k} {v}건" for k, v in bands.value_counts().sort_index().items()))


if __name__ == "__main__":
    main()
