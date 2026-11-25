"""공통 유틸: 데이터 로드/정제, 법령 단위 분할.

분할   : 법령군(법·시행령·시행규칙 묶음) 단위로 train 70 / val 15 / test 15
타깃   : 라벨 (규제 / 비규제)  -> y = 1 / 0
입력   : 법령명, 법령구분, 소관부처, 장절, 조문번호, 조문제목, 조문원문
제외   : 규표시, 라벨근거, AI규제판단, 비대상유형(번호), AI판단사유  (정답 누설 컬럼)
"""
from __future__ import annotations

import hashlib
from difflib import SequenceMatcher
import re
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
CSV_PATH = ROOT / "articles.csv"
OUT_DIR = ROOT / "outputs"
CACHE_PATH = OUT_DIR / "articles_clean.pkl"
PROMPT_DIR = Path(__file__).resolve().parent / "prompts"
RULE_DIR = Path(__file__).resolve().parent / "rules"

INPUT_COLS = ["법령명", "법령구분", "소관부처", "장절", "조문번호", "조문제목", "조문원문"]
LEAK_COLS = ["규표시", "라벨근거", "AI규제판단", "비대상유형번호", "비대상유형", "AI판단사유"]
CLASSES = ["비규제", "규제"]  # y = 0, 1

_RE_AMEND = re.compile(r"<\s*(?:개정|신설|전문개정|본조신설|제목개정|단서신설)[^>]*>")
_RE_AMEND2 = re.compile(r"\[(?:전문개정|본조신설|제목개정|종전 제)[^\]]*\]")
_RE_IMG = re.compile(r"<img[^>]*>")
_RE_WS = re.compile(r"[ \t\r\f\v]+")


def clean_text(s: pd.Series) -> pd.Series:
    """개정 이력 태그·이미지 태그 제거, 공백 정리."""
    s = s.fillna("").astype(str)
    s = s.str.replace(_RE_IMG, " ", regex=True)
    s = s.str.replace(_RE_AMEND, " ", regex=True)
    s = s.str.replace(_RE_AMEND2, " ", regex=True)
    s = s.str.replace(_RE_WS, " ", regex=True).str.strip()
    return s


def law_family(law: pd.Series) -> pd.Series:
    """법령군 이름: '○○법', '○○법 시행령', '○○법 시행규칙' 을 한 묶음으로 본다."""
    return law.fillna("").astype(str).str.replace(r"\s*(시행령|시행규칙)$", "", regex=True).str.replace(r"\s", "", regex=True)


def _hash100(key: str) -> int:
    return int(hashlib.md5(f"fam-{key}".encode()).hexdigest(), 16) % 100


def _split_of(family: str) -> str:
    """법령군 해시 기반 고정 분할. 법·시행령·시행규칙은 항상 같은 split 에 들어간다."""
    h = _hash100(family)
    return "train" if h < 70 else ("val" if h < 85 else "test")


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    """원본 컬럼을 가진 DataFrame -> 모델 입력용 컬럼(text, title ...) 추가."""
    df = df.copy()
    for c in INPUT_COLS:
        if c not in df.columns:
            df[c] = ""
    df["text"] = clean_text(df["조문원문"])
    df["title"] = df["조문제목"].fillna("").astype(str).str.strip()
    df["law"] = df["법령명"].fillna("").astype(str).str.strip()
    df["kind"] = df["법령구분"].fillna("").astype(str).str.strip()
    df["dept"] = df["소관부처"].fillna("").astype(str).str.strip()
    df["chapter"] = df["장절"].fillna("").astype(str).str.strip()
    df["artno"] = df["조문번호"].fillna("").astype(str).str.strip()
    df["n_char"] = df["text"].str.len()
    return df


# 「행정규제기본법」 제3조제2항: 국회·법원·헌법재판소·선거관리위원회·감사원 사무는 적용 제외.
# 이 기관들의 규칙은 내용과 무관하게 등록규제가 될 수 없으므로 학습에서 뺀다.
EXEMPT_KINDS = ["대법원규칙", "헌법재판소규칙", "국회규칙", "중앙선거관리위원회규칙", "선거관리위원회규칙",
                "감사원규칙", "헌법", "대통령긴급명령"]
PORTAL_PATH = OUT_DIR / "portal_articles.csv"
# CSV 라벨을 그대로 정답으로 쓴다. True 로 바꾸면 규제정보포털 목록으로 라벨을 고치거나 행을 제외한다.
USE_PORTAL = False
_RE_HEAD = re.compile(r"^제\d+조(?:의\d+)?\s*(?:\([^)]*\))?\s*")


def norm_name(s: pd.Series) -> pd.Series:
    """법령명·조문제목 비교용 정규화 (공백, 가운뎃점 표기 차이 제거)."""
    return s.fillna("").astype(str).str.replace(r"[\s·ㆍ・･‧]", "", regex=True)


def add_portal_info(df: pd.DataFrame) -> pd.DataFrame:
    """포털 목록을 (법령명, 조문번호)로 붙인다: portal_icon, portal_title_sim, relabeled.

    포털에는 '규'인데 CSV 라벨이 비규제이고 조문 제목이 같은 행은 규제로 고친다(CSV 수집 이후 등록분).
    """
    if not (USE_PORTAL and PORTAL_PATH.exists()):
        return df
    po = pd.read_csv(PORTAL_PATH, dtype=str).fillna("")
    po = po[po["basis"].isin(["01", "02", "03"]) & (po["조문번호"] != "")]
    po["key"] = norm_name(po["law"]) + "|" + po["조문번호"]
    key = norm_name(df["law"]) + "|" + df["artno"]
    df["portal_icon"] = key.map(po.groupby("key")["icon"].agg(lambda s: "".join(sorted(set(s))))).fillna("")
    pt = key.map(po[po["icon"] == "규"].drop_duplicates("key").set_index("key")["portal_title"])
    a, b = norm_name(pt), norm_name(df["title"])
    sim = pd.Series(np.nan, index=df.index)
    has = pt.notna()
    sim[has & (a == b)] = 1.0
    for i in df.index[has & (a != b)]:
        sim[i] = SequenceMatcher(None, a[i], b[i]).ratio()
    df["portal_title_sim"] = sim
    df["relabeled"] = (df["y"] == 0) & (sim == 1.0)
    df.loc[df["relabeled"], "y"] = 1
    return df


def drop_reasons(df: pd.DataFrame) -> pd.Series:
    """행별 학습 제외 사유 ('' = 사용). 앞선 사유가 우선한다."""
    reason = pd.Series("", index=df.index)

    def mark(mask, name):
        reason[mask & (reason == "")] = name

    body = df["text"].str.replace(_RE_HEAD, "", regex=True)
    mark(body.str.match(r"^삭제\s*(<[^>]*>)?\s*$") | df["text"].str.match(r"^제\d+조(?:의\d+)?\s*삭제"), "삭제 조문")
    mark(body.str.len() < 5, "본문 없음(조문번호만 있음)")
    mark(df["kind"].isin(EXEMPT_KINDS), "행정규제기본법 적용제외 기관의 법령")

    if "portal_icon" in df.columns:  # 규제정보포털 아이콘 표 (crawl_portal.py)
        mark((df["y"] == 1) & (df["portal_title_sim"] < 0.5),
             "포털 규제카드와 현행 조문 제목이 크게 다름(조문 이동 의심)")
        mark((df["y"] == 0) & df["portal_icon"].str.contains("위|국"), "포털 '위'·'국' 아이콘 조문(규제 위임·조약 근거)")
    return reason


def load_data(refresh: bool = False, keep_dropped: bool = False) -> pd.DataFrame:
    """정제 + split 이 붙은 데이터 (pickle 캐시). 기본은 학습 제외 행을 뺀 것."""
    if not CACHE_PATH.exists() or refresh:
        OUT_DIR.mkdir(exist_ok=True)
        raw = pd.read_csv(CSV_PATH)
        df = prepare(raw)
        df["y"] = (df["라벨"] == "규제").astype(np.int8)
        df["family"] = law_family(df["law"])
        df["split"] = df["family"].map(_split_of)
        df["fold"] = df["family"].map(lambda k: _hash100("cv" + k) % 5)  # 학습 분할 안의 교차검증용
        df = add_portal_info(df)
        df["drop_reason"] = drop_reasons(df)
        keep = ["법령ID", "법령일련번호", "조문번호", "law", "kind", "dept", "chapter", "artno",
                "title", "text", "n_char", "y", "split", "fold", "family", "drop_reason", "AI규제판단", "출처URL"]
        keep += [c for c in ("portal_icon", "portal_title_sim", "relabeled") if c in df.columns]
        df[keep].to_pickle(CACHE_PATH)
    df = pd.read_pickle(CACHE_PATH)
    if not keep_dropped:
        df = df[df["drop_reason"] == ""]
    return df.reset_index(drop=True)


if __name__ == "__main__":  # python featllm/common.py  -> 캐시 재생성 + 정제 요약
    d = load_data(refresh=True, keep_dropped=True)
    s = d.groupby("drop_reason")["y"].agg(행수="size", 규제="sum").sort_values("행수", ascending=False)
    s.index = [i or "(사용)" for i in s.index]
    print(s.to_string())
    k = d[d.drop_reason == ""]
    print(f"\n사용 {len(k):,}행 / 전체 {len(d):,}행,  규제 비율 {k.y.mean():.3f}")
    print(k.groupby("split").y.agg(["size", "mean"]).round(3).to_string())
