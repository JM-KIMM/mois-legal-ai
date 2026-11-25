"""저장된 BERT 모델(outputs/bert_model)로 검증/평가 조문을 채점한다 (학습 없음, 조문을 자르지 않음).

    python -X utf8 -u bert/score_bert.py

결과: outputs/bert_predictions.csv (val/test 행의 score = 모델이 준 규제확률 원값)
"""
from __future__ import annotations

import numpy as np
import torch
from sklearn.metrics import average_precision_score, roc_auc_score
from transformers import AutoModelForSequenceClassification, AutoTokenizer

from train_bert import OUT_DIR, load_data, log, predict, tokenize


def main() -> None:
    df = load_data()
    y = df["y"].to_numpy()
    tok = AutoTokenizer.from_pretrained(OUT_DIR / "bert_model")
    ids = tokenize(df, tok)
    lens = np.array([len(x) for x in ids])
    model = AutoModelForSequenceClassification.from_pretrained(OUT_DIR / "bert_model", dtype=torch.float32).cuda()
    out = df[["법령ID", "law", "조문번호", "title", "split", "y"]].copy()
    out["score"] = np.nan
    for name in ("val", "test"):
        idx = np.flatnonzero((df["split"] == name).to_numpy())
        p = predict(model, idx, ids, lens, tok.pad_token_id)
        out.loc[df.index[idx], "score"] = p
        log(f"채점 {name}: AUROC {roc_auc_score(y[idx], p):.4f}, AP {average_precision_score(y[idx], p):.4f}")
    out[out["score"].notna()].to_csv(OUT_DIR / "bert_predictions.csv", index=True, index_label="row", encoding="utf-8-sig")
    log("저장: outputs/bert_predictions.csv")


if __name__ == "__main__":
    main()
