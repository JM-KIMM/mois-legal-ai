"""원문 기반 점수 피처 (v4 용).

조문 원문(제목 + 본문)의 글자 n-gram TF-IDF 로 학습한 로지스틱 회귀의 규제 확률을 컬럼 하나로 만든다.
- 학습 행: 법령군 단위 5-fold 로 자기 자신이 학습에 들어가지 않은 모델의 점수 (out-of-fold)
- 검증/평가 행: 학습 분할 전체로 학습한 모델의 점수
모델은 outputs/text_model.pkl 에 저장해 predict.py 가 새 조문에 그대로 쓴다.
"""
from __future__ import annotations

import pickle

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline

from common import OUT_DIR

SCORE_CACHE = OUT_DIR / "text_score.pkl"
MODEL_PATH = OUT_DIR / "text_model.pkl"


def _doc(df: pd.DataFrame) -> pd.Series:
    return df["title"] + " " + df["text"].str.slice(0, 3000)


def _model():
    return make_pipeline(
        TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 3), min_df=5, max_features=300_000,
                        sublinear_tf=True, dtype=np.float32),
        LogisticRegression(C=3, max_iter=300))


def compute(df: pd.DataFrame, refresh: bool = False) -> pd.Series:
    """load_data() 의 df 와 index 가 같은 text_score Series."""
    if SCORE_CACHE.exists() and not refresh:
        s = pd.read_pickle(SCORE_CACHE)
        if len(s) == len(df):
            return s
    doc, y = _doc(df), df["y"].to_numpy()
    tr = (df["split"] == "train").to_numpy()
    fold = df["fold"].to_numpy()
    score = np.zeros(len(df))
    for f in range(5):
        fit_m, app_m = tr & (fold != f), tr & (fold == f)
        score[app_m] = _model().fit(doc[fit_m], y[fit_m]).predict_proba(doc[app_m])[:, 1]
    full = _model().fit(doc[tr], y[tr])
    score[~tr] = full.predict_proba(doc[~tr])[:, 1]
    with open(MODEL_PATH, "wb") as fh:
        pickle.dump(full, fh)
    s = pd.Series(score.round(3), index=df.index, name="text_score")
    s.to_pickle(SCORE_CACHE)
    return s


def score_new(df: pd.DataFrame) -> np.ndarray:
    """저장된 모델로 새 조문의 점수를 계산 (predict.py 용)."""
    with open(MODEL_PATH, "rb") as fh:
        model = pickle.load(fh)  # noqa: S301 - 이 프로젝트가 직접 저장한 파일
    return model.predict_proba(_doc(df))[:, 1].round(3)
