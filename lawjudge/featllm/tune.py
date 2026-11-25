"""규칙 세트(rules/<tag>/)별로 가중치 학습·결합 방식을 바꿔 가며 비교한다 (LLM 호출 없음).

    python featllm/tune.py                 # rules/ 아래 모든 tag
    python featllm/tune.py v2_hints v2_base

결합 방식
  mean-200   : 논문 그대로 (trial 별 비음수 가중치, Adam 200 epoch, lr 0.01) -> 확률 평균
  mean-conv  : 같은 모델을 수렴할 때까지 (1000 epoch, lr 0.05)
  mean-bias  : trial 별 모델에 편향 항 추가
  joint-nn   : 모든 trial 의 규칙을 한 모델에 넣고 비음수 가중치 + 편향을 함께 학습
  joint-lr   : 모든 규칙을 일반 로지스틱 회귀에 (부호 제약 없음)
  joint-gbm  : 모든 규칙을 그래디언트 부스팅에 (규칙 간 조합까지 학습)
선택은 val, 보고는 test.
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, roc_auc_score

from generate_rules import RULE_DIR
from rules_io import apply_trial, load_trial, trial_files
from tabular import load_table
from train import fit, fit_joint, proba


def sig(x):
    return 1 / (1 + np.exp(-x))


def evaluate_tag(tag: str, df, table) -> list[dict]:
    y = df.y.to_numpy().astype(np.float64)
    tr, va, te = [(df.split == s).to_numpy() for s in ("train", "val", "test")]
    Z = []
    for f in trial_files(RULE_DIR / tag):
        try:
            Z.append(apply_trial(load_trial(f), table))
        except Exception as e:  # noqa: BLE001
            print(f"  ! {tag}/{f.name} 제외: {type(e).__name__}: {e}")
    if not Z:
        return []
    P = {}
    P["mean-200"] = np.mean([proba(z["no"], z["yes"], *fit(z["no"][tr], z["yes"][tr], y[tr])) for z in Z], axis=0)
    P["mean-conv"] = np.mean([proba(z["no"], z["yes"], *fit(z["no"][tr], z["yes"][tr], y[tr], epochs=1000, lr=0.05))
                              for z in Z], axis=0)
    pb = []
    for z in Z:
        F = np.hstack([z["yes"], z["no"]]).astype(np.float64)
        sign = np.r_[np.ones(z["yes"].shape[1]), -np.ones(z["no"].shape[1])]
        b, w = fit_joint(F[tr], sign, y[tr])
        pb.append(sig(b + F @ (sign * w)))
    P["mean-bias"] = np.mean(pb, axis=0)
    F = np.hstack([np.hstack([z["yes"], z["no"]]) for z in Z]).astype(np.float64)
    sign = np.concatenate([np.r_[np.ones(z["yes"].shape[1]), -np.ones(z["no"].shape[1])] for z in Z])
    b, w = fit_joint(F[tr], sign, y[tr])
    P["joint-nn"] = sig(b + F @ (sign * w))
    lr = LogisticRegression(C=0.3, max_iter=500, class_weight="balanced").fit(F[tr], y[tr])
    P["joint-lr"] = lr.predict_proba(F)[:, 1]
    gb = HistGradientBoostingClassifier(max_iter=300, learning_rate=0.1, random_state=0).fit(F[tr], y[tr])
    P["joint-gbm"] = gb.predict_proba(F)[:, 1]
    single = float(np.mean([roc_auc_score(y[te], proba(z["no"], z["yes"], *fit(z["no"][tr], z["yes"][tr], y[tr]))[te])
                            for z in Z]))
    rows = []
    for name, p in P.items():
        rows.append({"tag": tag, "trials": len(Z), "rules": F.shape[1], "combine": name,
                     "val_auroc": round(roc_auc_score(y[va], p[va]), 4), "test_auroc": round(roc_auc_score(y[te], p[te]), 4),
                     "test_ap": round(average_precision_score(y[te], p[te]), 4), "single_trial_auroc": round(single, 4)})
    return rows


def main() -> None:
    tags = sys.argv[1:] or sorted(p.name for p in RULE_DIR.iterdir() if p.is_dir())
    df, table = load_table()
    rows = []
    for tag in tags:
        rows += evaluate_tag(tag, df, table)
    res = pd.DataFrame(rows)
    pd.set_option("display.width", 200)
    print(res.pivot(index="tag", columns="combine", values="test_auroc")
          .assign(trials=res.groupby("tag").trials.first(), single=res.groupby("tag").single_trial_auroc.first())
          .to_string())
    print("\n[val AUROC]\n" + res.pivot(index="tag", columns="combine", values="val_auroc").to_string())
    print("\n[test AP]\n" + res.pivot(index="tag", columns="combine", values="test_ap").to_string())
    out = RULE_DIR.parent.parent / "outputs" / "tuning.csv"
    res.to_csv(out, index=False, encoding="utf-8-sig")
    print(f"\n저장: {out}")


if __name__ == "__main__":
    main()
