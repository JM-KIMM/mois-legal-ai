"""BERT 채점 결과를 FeatLLM / TF-IDF 와 같은 평가 조문으로 비교한다.

    python -X utf8 bert/report_bert.py

- 네 칸 표: 확률 0.5 이상 = 규제, 검증 조문에서 F1 이 가장 높았던 기준, 규제의 90% 를 잡는 기준
- 확률 구간별 실제 규제 비율 (원값 / 검증 조문으로 보정한 값)
- 학습 조문과 원문이 같은 평가 조문, 이름이 겹치는 법령군을 뺀 성능
보정 곡선은 outputs/bert_calibration.json 에 저장한다.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import average_precision_score, precision_recall_curve, roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "featllm"))
from common import OUT_DIR, load_data  # noqa: E402


def cells(y: np.ndarray, p: np.ndarray, thr: float) -> dict:
    pred = p >= thr
    tn, fp = int(((y == 0) & ~pred).sum()), int(((y == 0) & pred).sum())
    fn, tp = int(((y == 1) & ~pred).sum()), int(((y == 1) & pred).sum())
    return {"기준": round(float(thr), 3), "비규제→비규제": tn, "비규제→규제": fp, "규제→비규제": fn, "규제→규제": tp,
            "탐지율": round(tp / max(tp + fn, 1), 3), "정밀도": round(tp / max(tp + fp, 1), 3),
            "정확도": round((tp + tn) / len(y), 3)}


def f1_threshold(y: np.ndarray, p: np.ndarray) -> float:
    pr, rc, th = precision_recall_curve(y, p)
    f1 = 2 * pr[:-1] * rc[:-1] / np.maximum(pr[:-1] + rc[:-1], 1e-12)
    return float(th[int(np.argmax(f1))])


def recall_threshold(y: np.ndarray, p: np.ndarray, target: float = 0.9) -> float:
    return float(np.quantile(p[y == 1], 1 - target))


def reliability(y: np.ndarray, p: np.ndarray) -> pd.DataFrame:
    edges = [0, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0001]
    rows = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (p >= lo) & (p < hi)
        if m.any():
            rows.append({"확률 구간": f"{lo:.2f}-{min(hi, 1):.2f}", "조문 수": int(m.sum()),
                         "평균 예측확률": round(float(p[m].mean()), 3), "실제 규제 비율": round(float(y[m].mean()), 3)})
    return pd.DataFrame(rows)


def main() -> None:
    pd.set_option("display.width", 250, "display.unicode.east_asian_width", True)
    df = load_data()
    b = pd.read_csv(OUT_DIR / "bert_predictions.csv").set_index("row")
    o = pd.read_csv(OUT_DIR / "predictions.csv")
    o.index = df.index  # predictions.csv 는 load_data() 와 같은 행 순서
    assert (o.loc[b.index, "조문번호"].fillna("") == b["조문번호"].fillna("")).all() and (o.loc[b.index, "y"] == b["y"]).all()
    d = b.join(o[["prob", "prob_tfidf"]])
    va, te = d[d.split == "val"], d[d.split == "test"]

    # 검증 조문으로 보정 (단조 회귀) -> 저장
    iso = IsotonicRegression(y_min=0, y_max=1, out_of_bounds="clip").fit(va["score"], va["y"])
    grid = np.unique(np.concatenate([np.linspace(0, 1, 201), iso.X_thresholds_]))
    (OUT_DIR / "bert_calibration.json").write_text(
        json.dumps({"x": grid.round(6).tolist(), "y": iso.predict(grid).round(6).tolist()}), encoding="utf-8")
    d["prob_bert"] = iso.predict(d["score"])
    va, te = d[d.split == "val"], d[d.split == "test"]
    yv, yt = va["y"].to_numpy(), te["y"].to_numpy()

    models = {"FeatLLM (joint)": "prob", "원문 TF-IDF + 로지스틱": "prob_tfidf", "BERT (A.X-Encoder) 원값": "score",
              "BERT 보정값": "prob_bert"}
    print(f"=== 평가 조문 {len(te):,}건 (규제 {int(yt.sum()):,}, 비규제 {int((yt == 0).sum()):,}) ===")
    for title, pick in (("확률 0.5 이상 = 규제", lambda c: 0.5),
                        ("검증 조문에서 F1 최고였던 기준", lambda c: f1_threshold(yv, va[c].to_numpy())),
                        ("규제의 90% 를 잡는 기준", lambda c: recall_threshold(yt, te[c].to_numpy()))):
        rows = {name: cells(yt, te[c].to_numpy(), pick(c)) for name, c in models.items()}
        print(f"\n--- {title} ---")
        print(pd.DataFrame(rows).T.to_string())
    print("\n--- 순위 지표 ---")
    print(pd.DataFrame({name: {"AUROC": round(roc_auc_score(yt, te[c]), 4), "AP": round(average_precision_score(yt, te[c]), 4),
                               "Brier": round(float(np.mean((te[c] - yt) ** 2)), 4)}
                        for name, c in models.items()}).T.to_string())

    for name, c in (("BERT 원값", "score"), ("BERT 보정값", "prob_bert")):
        print(f"\n--- {name}: 확률 구간별 실제 규제 비율 (평가 조문) ---")
        print(reliability(yt, te[c].to_numpy()).to_string(index=False))

    # 누수에 가까운 조문을 뺀 성능
    tr_df, te_df = df[df["split"] == "train"], df.loc[te.index]
    same_text = te_df["text"].isin(set(tr_df["text"])).to_numpy()
    tr_fam = sorted(set(tr_df["family"]))
    te_fam = sorted(set(te_df["family"]))
    related = {f for f in te_fam for g in tr_fam if len(g) >= 3 and len(f) >= 3 and (f.startswith(g) or g.startswith(f))}
    rel_fam = te_df["family"].isin(related).to_numpy()
    print(f"\n--- 누수 의심 조문 제외 (BERT 원값, 0.5 기준) ---")
    print(f"학습 조문과 원문이 같은 평가 조문 {int(same_text.sum())}건, 이름이 겹치는 법령군 {len(related)}개 ({int(rel_fam.sum())}건)")
    rows = {}
    for name, keep in (("전체", np.ones(len(te), bool)), ("원문 같은 조문 제외", ~same_text),
                       ("둘 다 제외", ~same_text & ~rel_fam)):
        r = cells(yt[keep], te["score"].to_numpy()[keep], 0.5)
        r["AUROC"] = round(roc_auc_score(yt[keep], te["score"].to_numpy()[keep]), 4)
        r["조문 수"] = int(keep.sum())
        rows[name] = r
    print(pd.DataFrame(rows).T.to_string())
    d.to_csv(OUT_DIR / "bert_predictions.csv", index_label="row", encoding="utf-8-sig")


if __name__ == "__main__":
    main()
