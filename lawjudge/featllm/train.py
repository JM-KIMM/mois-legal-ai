"""FeatLLM 학습·평가.

    python featllm/train.py                       # 기본: rules/v2_hints_all, joint 결합
    python featllm/train.py --rules-dir featllm/rules/base_v1 --combine mean --epochs 200 --lr 0.01   # 논문 그대로

결합 방식 (--combine)
  mean  : 논문 3.2. trial 마다 logit_k = max(w_k,0)·z_k (편향 없음), Softmax -> trial 확률 평균
  joint : 모든 trial 의 규칙을 한 모델에 넣어 비음수 가중치 + 편향을 함께 학습
          logit = b + Σ w_i·[규제 조건 i 충족] − Σ v_j·[비규제 조건 j 충족],  w, v ≥ 0
두 방식 모두 두 클래스의 손실 비중이 같도록 가중한다. 분류 임계값은 val F1 최대점.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from sklearn.metrics import average_precision_score, precision_recall_curve, roc_auc_score

from common import OUT_DIR
from generate_rules import RULE_DIR
from rules_io import CLASSES, apply_trial, load_trial, trial_files
from tabular import FEATURES, V1, load_table

DEFAULT_RULES = RULE_DIR / "fam_hints_all"


def fit(z_no: np.ndarray, z_yes: np.ndarray, y: np.ndarray, epochs: int = 200, lr: float = 0.01):
    """논문 식(2)의 선형모델을 Adam 으로 학습. 반환: (w_no, w_yes) - 음수는 0 으로 취급.

    논문은 클래스 균형을 맞춘 k-shot 으로 학습한다. 편향이 없는 모델이라 불균형 데이터를 그대로 쓰면
    소수 클래스(규제) 가중치가 0 으로 무너지므로, 두 클래스의 손실 비중이 같도록 표본 가중치를 준다.
    """
    sw = np.where(y == 1, 0.5 / max(y.sum(), 1), 0.5 / max((1 - y).sum(), 1))
    Z = [z_no.astype(np.float64), z_yes.astype(np.float64)]
    W = [np.ones(Z[0].shape[1]), np.ones(Z[1].shape[1])]
    M = [np.zeros_like(w) for w in W]
    V = [np.zeros_like(w) for w in W]
    b1, b2, eps = 0.9, 0.999, 1e-8
    for t in range(1, epochs + 1):
        d = Z[1] @ np.maximum(W[1], 0) - Z[0] @ np.maximum(W[0], 0)   # logit_yes - logit_no
        g = (1 / (1 + np.exp(-d)) - y) * sw                           # dCE/dd (클래스 균형)
        grads = [-(Z[0].T @ g) * (W[0] > 0), (Z[1].T @ g) * (W[1] > 0)]
        for i in range(2):
            M[i] = b1 * M[i] + (1 - b1) * grads[i]
            V[i] = b2 * V[i] + (1 - b2) * grads[i] ** 2
            W[i] -= lr * (M[i] / (1 - b1 ** t)) / (np.sqrt(V[i] / (1 - b2 ** t)) + eps)
    return np.maximum(W[0], 0), np.maximum(W[1], 0)


def proba(z_no, z_yes, w_no, w_yes):
    return 1 / (1 + np.exp(-(z_yes @ w_yes - z_no @ w_no)))


def fit_joint(F: np.ndarray, sign: np.ndarray, y: np.ndarray, l2: float = 1e-5):
    """비음수 가중치 + 편향 로지스틱 (클래스 균형 가중, L-BFGS-B). 반환: (b, w)"""
    sw = np.where(y == 1, 0.5 / y.sum(), 0.5 / (1 - y).sum())

    def obj(theta):
        b, w = theta[0], theta[1:]
        z = b + F @ (sign * w)
        loss = np.sum(sw * (np.logaddexp(0, z) - y * z)) + l2 * np.sum(w * w)
        r = sw * (1 / (1 + np.exp(-z)) - y)
        return loss, np.concatenate([[r.sum()], sign * (F.T @ r) + 2 * l2 * w])

    x0 = np.r_[0.0, np.full(F.shape[1], 0.3)]
    res = minimize(obj, x0, jac=True, method="L-BFGS-B", bounds=[(None, None)] + [(0, None)] * F.shape[1],
                   options={"maxiter": 300})
    return float(res.x[0]), res.x[1:]


def stack(Z: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    """trial 들의 규칙을 옆으로 이어 붙인다. 반환: (F, sign) - sign 은 규제 조건 +1, 비규제 조건 -1"""
    F = np.hstack([np.hstack([z["yes"], z["no"]]) for z in Z]).astype(np.float64)
    sign = np.concatenate([np.r_[np.ones(z["yes"].shape[1]), -np.ones(z["no"].shape[1])] for z in Z])
    return F, sign


def fit_calibration(score: np.ndarray, y: np.ndarray) -> dict:
    """모델 점수 -> 실제 규제 비율에 맞춘 확률 (val 로 학습).

    점수의 logit 에 대한 로지스틱 회귀(Platt 보정)라서 순위는 그대로 두고 값만 매끄럽게 옮긴다.
    저장·재사용이 쉽도록 0~1 격자 위의 꺾은선 {x, y} 로 반환한다.
    """
    from sklearn.linear_model import LogisticRegression
    lg = lambda v: np.log(np.clip(v, 1e-6, 1 - 1e-6) / (1 - np.clip(v, 1e-6, 1 - 1e-6)))  # noqa: E731
    m = LogisticRegression(C=1e6, max_iter=1000).fit(lg(score).reshape(-1, 1), y)
    x = np.linspace(0, 1, 2001)
    return {"x": x.tolist(), "y": m.predict_proba(lg(x).reshape(-1, 1))[:, 1].tolist()}


def calibrate(score: np.ndarray, cal: dict) -> np.ndarray:
    return np.interp(score, cal["x"], cal["y"])


def reliability(y: np.ndarray, prob: np.ndarray) -> pd.DataFrame:
    """확률 구간별로 '모델이 말한 확률'과 '실제 규제 비율'을 비교한 표."""
    edges = [0, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0001]
    b = np.digitize(prob, edges) - 1
    rows = []
    for i in range(len(edges) - 1):
        m = b == i
        if m.any():
            rows.append({"확률 구간": f"{edges[i]:.2f}-{min(edges[i + 1], 1):.2f}", "조문 수": int(m.sum()),
                         "평균 예측확률": round(float(prob[m].mean()), 3), "실제 규제 비율": round(float(y[m].mean()), 3)})
    return pd.DataFrame(rows)


def best_threshold(y, p):
    prec, rec, thr = precision_recall_curve(y, p)
    f1 = 2 * prec * rec / np.clip(prec + rec, 1e-12, None)
    return float(thr[int(np.argmax(f1[:-1]))])


def metrics(y, p, thr):
    pred = p >= thr
    tp = int((pred & (y == 1)).sum()); fp = int((pred & (y == 0)).sum()); fn = int((~pred & (y == 1)).sum())
    prec = tp / max(tp + fp, 1); rec = tp / max(tp + fn, 1)
    return {"auroc": round(float(roc_auc_score(y, p)), 4), "ap": round(float(average_precision_score(y, p)), 4),
            "f1": round(2 * prec * rec / max(prec + rec, 1e-12), 4), "precision": round(prec, 4),
            "recall": round(rec, 4), "accuracy": round(float((pred == (y == 1)).mean()), 4)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules-dir", type=Path, default=DEFAULT_RULES)
    ap.add_argument("--combine", choices=["mean", "joint"], default="joint")
    ap.add_argument("--epochs", type=int, default=1000, help="mean 결합에서 trial 별 학습 epoch (논문 200)")
    ap.add_argument("--lr", type=float, default=0.05, help="mean 결합의 학습률 (논문 0.01)")
    ap.add_argument("--baseline", action="store_true", help="일반 지도학습 기준선도 평가")
    args = ap.parse_args()

    df, table = load_table()
    y = df.y.to_numpy().astype(np.float64)
    tr, va, te = [(df.split == s).to_numpy() for s in ("train", "val", "test")]
    files = trial_files(args.rules_dir)
    if not files:
        raise SystemExit(f"{args.rules_dir} 에 trial_*.json 이 없습니다. generate_rules.py 를 먼저 실행하세요.")

    Z, T = [], []
    for f in files:
        t = load_trial(f)
        try:
            Z.append(apply_trial(t, table))
            T.append(t)
        except Exception as e:  # noqa: BLE001
            print(f"  ! {f.name} 제외: {type(e).__name__}: {e}")
    if not Z:
        raise SystemExit("사용할 수 있는 trial 이 없습니다.")

    # trial 별 모델 (mean 결합 + 단일 trial 성능)
    W = [fit(z["no"][tr], z["yes"][tr], y[tr], args.epochs, args.lr) for z in Z]
    P = [proba(z["no"], z["yes"], *w) for z, w in zip(Z, W)]
    p_mean = np.mean(P, axis=0)
    # joint 결합
    F, sign = stack(Z)
    b, w = fit_joint(F[tr], sign, y[tr])
    p_joint = 1 / (1 + np.exp(-(b + F @ (sign * w))))

    res = {}

    def add(name, p):
        thr = best_threshold(y[va], p[va])
        res[name] = metrics(y[te], p[te], thr)
        return thr

    n = len(Z)
    thr_joint = add(f"FeatLLM {n} trials, joint 결합", p_joint)
    thr_mean = add(f"FeatLLM {n} trials, mean 결합 (논문 방식)", p_mean)
    res["단일 trial 평균"] = {"auroc": round(float(np.mean([roc_auc_score(y[te], p[te]) for p in P])), 4)}
    p_final, thr = (p_joint, thr_joint) if args.combine == "joint" else (p_mean, thr_mean)

    if args.baseline:
        from sklearn.ensemble import HistGradientBoostingClassifier
        cat = [c for c in V1 if FEATURES[c][1] == "cat"]
        X = table[V1].copy()
        for c in cat:
            X[c] = X[c].astype("category")
        gb = HistGradientBoostingClassifier(categorical_features=cat, max_iter=300, learning_rate=0.1, random_state=0)
        add("기준선: 표 피처(v1) + 그래디언트 부스팅", gb.fit(X[tr], y[tr]).predict_proba(X)[:, 1])
        add("기준선: 원문 TF-IDF + 로지스틱 회귀", table["text_score"].to_numpy())

    print("\n=== TEST (법령 단위 분리, n=%d, 규제비율 %.3f) ===" % (te.sum(), y[te].mean()))
    print(pd.DataFrame(res).T.to_string())

    # 규칙별 가중치 표 + 모델 저장 (stack 과 같은 순서: trial 마다 yes 규칙, no 규칙)
    rows, trials, j = [], [], 0
    for t, z, (w_no, w_yes) in zip(T, Z, W):
        ny, nn = z["yes"].shape[1], z["no"].shape[1]
        trials.append({"file": f"trial_{t['trial']}.json", "w_no": w_no.tolist(), "w_yes": w_yes.tolist(),
                       "joint_w_yes": w[j:j + ny].tolist(), "joint_w_no": w[j + ny:j + ny + nn].tolist()})
        for c in ("yes", "no"):
            for k in range(z[c].shape[1]):
                col = z[c][tr][:, k].astype(bool)
                # 규칙 이름은 생성된 함수의 출력 컬럼명을 쓴다 (함수가 조건 순서를 바꾸는 경우가 있어 위치로 맞추지 않는다)
                rows.append({"trial": t["trial"], "class": "규제" if c == "yes" else "비규제",
                             "rule": t["rule_names"][c][k],
                             "weight_joint": round(float(w[j]), 4), "coverage": round(float(col.mean()), 4),
                             "규제비율(충족시)": round(float(y[tr][col].mean()), 4) if col.any() else None})
                j += 1

    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "model.json").write_text(json.dumps(
        {"combine": args.combine, "threshold": thr, "bias": b, "rules_dir": str(args.rules_dir),
         "classes": CLASSES, "trials": trials}, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT_DIR / "metrics.json").write_text(json.dumps({"test": res, "threshold": thr, "combine": args.combine},
                                                     ensure_ascii=False, indent=1), encoding="utf-8")
    pd.DataFrame(rows).to_csv(OUT_DIR / "rule_weights.csv", index=False, encoding="utf-8-sig")
    # 확률 보정: 점수를 "이 점수대 조문 중 실제 규제 비율"로 바꾼다 (val 로 맞추고 test 로 확인)
    cal = fit_calibration(p_final[va], y[va])
    prob = calibrate(p_final, cal)
    rel = reliability(y[te], prob[te])
    print()
    print("=== 보정된 확률의 신뢰도 (test) ===")
    print(rel.to_string(index=False))
    print("Brier 점수 %.4f (낮을수록 좋음; 항상 전체 비율로 답하면 %.4f)" % (
        float(np.mean((prob[te] - y[te]) ** 2)), float(y[te].mean() * (1 - y[te].mean()))))
    rel.to_csv(OUT_DIR / "calibration.csv", index=False, encoding="utf-8-sig")
    model = json.loads((OUT_DIR / "model.json").read_text(encoding="utf-8"))
    model["calibration"] = cal
    (OUT_DIR / "model.json").write_text(json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8")
    out = df[["법령ID", "law", "조문번호", "title", "split", "y"]].copy()
    out["prob"] = prob.round(4)
    if "text_score" in table.columns:  # 비교용: 원문 TF-IDF 기준선도 같은 방식으로 보정
        ts = table["text_score"].to_numpy()
        out["prob_tfidf"] = calibrate(ts, fit_calibration(ts[va], y[va])).round(4)
    out.to_csv(OUT_DIR / "predictions.csv", index=False, encoding="utf-8-sig")
    print(f"\n저장: outputs/model.json, metrics.json, rule_weights.csv, predictions.csv "
          f"(결합 {args.combine}, F1 기준 임계값 {thr:.3f}, 규칙 {F.shape[1]}개 중 가중치>0.05 {int((w > 0.05).sum())}개)")


if __name__ == "__main__":
    main()
