"""조문 텍스트 -> FeatLLM 용 표(tabular) 피처.

FeatLLM 은 범주형/수치형 컬럼을 가진 표 데이터를 전제로 하므로 조문 하나를 표의 한 행으로 가공한다.
피처 세트:
  v1 = 범주형 7 + 단순 표현 횟수 27                       (34개)
  v2 = v1 + 주어-행위 결합, 조문 위치, 법령 단위 맥락       (53개)
  v3 = v2 + 조문제목별 규제 비율(학습 라벨로 계산)          (53개)
  v4 = v2 + 원문 분류기 점수 text_score (text_score.py)    (53개)
FEATURES[name] = (설명, 종류, 범주 목록 or None)  -> 프롬프트의 Features 항목에 그대로 쓰인다.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from common import _RE_HEAD, OUT_DIR, load_data

TABLE_CACHE = OUT_DIR / "table.pkl"
TITLE_TE_PATH = OUT_DIR / "title_te.json"

TOP_MINISTRIES = [
    "국토교통부", "법무부", "행정안전부", "기후에너지환경부", "해양수산부", "재정경제부", "보건복지부", "산업통상부",
    "국방부", "교육부", "고용노동부", "농림축산식품부", "금융위원회", "문화체육관광부", "과학기술정보통신부",
    "중소벤처기업부", "산림청", "식품의약품안전처", "경찰청", "지식재산처", "국가보훈부", "소방청", "성평등가족부",
    "인사혁신처", "공정거래위원회", "국가유산청", "해양경찰청", "원자력안전위원회", "외교부", "방송미디어통신위원회",
]

# (범주, 조문제목 정규식) - 위에서부터 먼저 맞는 것
TITLE_CATEGORIES = [
    ("목적", r"^목적$"),
    ("정의", r"^정의$|용어"),
    ("적용범위·다른 법률과의 관계", r"적용\s?범위|다른 법|적용 ?배제|적용의 특례|준용"),
    ("벌칙·과태료", r"벌칙|과태료|양벌|몰수|벌금"),
    ("과징금·부담금·수수료", r"과징금|부담금|수수료|이행강제금|사용료|분담금"),
    ("취소·정지·명령 등 제재처분", r"취소|정지|폐쇄|시정|명령|행정처분|제재|처분기준"),
    ("허가·인가·승인·면허", r"허가|인가|승인|면허|특허"),
    ("등록·신고·지정·인증", r"등록|신고|지정|인증|검정|확인"),
    ("결격사유·자격", r"결격|자격|겸직|임원의"),
    ("준수사항·의무·금지", r"준수|의무|금지|제한|책임"),
    ("기준·요건", r"기준|요건|시설|규격"),
    ("검사·조사·보고·감독", r"검사|조사|점검|보고|감독|출입|단속|자료"),
    ("위원회·협의회", r"위원회|협의회|심의회|위원"),
    ("국가 등의 책무·계획", r"책무|계획|시책|대책|실태조사"),
    ("지원·보조·육성", r"지원|보조|육성|진흥|감면|융자|포상|특례"),
    ("권한 위임·위탁", r"위임|위탁"),
    ("청문·이의신청·권리구제", r"청문|이의|불복|심사청구|행정심판|의견"),
    ("조직·직무·정원", r"직무|정원|하부조직|소속|조직|설치|임기|직제"),
    ("교육·시험", r"교육|시험|훈련|연수"),
    ("서식·절차·통지", r"서식|절차|통지|통보|공고|고시|발급|신청"),
]

COUNT_FEATURES = [  # (컬럼명, 정규식, 설명)
    ("n_must", r"[여아어해워라]야\s?(?:한다|하며|하고|할|하는)", "number of obligation expressions such as '하여야 한다', '해야 한다'"),
    ("n_must_not", r"아니\s?된다|안\s?된다|할 수 없다|하지 못한다|금지", "number of prohibition expressions such as '아니 된다', '할 수 없다', '금지'"),
    ("n_may", r"수 있다", "number of discretionary/permissive expressions '~할 수 있다'"),
    ("n_permit", r"허가|인가|승인|면허|특허", "number of mentions of permits/approvals/licences (허가, 인가, 승인, 면허, 특허)"),
    ("n_register", r"등록|신고|지정|인증|검정", "number of mentions of registration/notification/designation/certification (등록, 신고, 지정, 인증)"),
    ("n_submit", r"제출|보고|통보|통지|신청", "number of mentions of submitting/reporting/applying (제출, 보고, 통보, 신청)"),
    ("n_sanction", r"취소|정지|폐쇄|시정|개선명령|조치명령|명할 수|명하여야", "number of mentions of administrative sanctions/orders (취소, 정지, 폐쇄, 시정, 명령)"),
    ("n_levy", r"과징금|부담금|이행강제금|수수료|사용료|가산금", "number of mentions of monetary charges (과징금, 부담금, 이행강제금, 수수료)"),
    ("n_criminal", r"징역|벌금|과태료|몰수", "number of mentions of criminal penalties or administrative fines (징역, 벌금, 과태료)"),
    ("n_support", r"지원|보조|육성|진흥|감면|융자|출연|포상", "number of mentions of support/subsidy/promotion (지원, 보조, 육성, 진흥, 감면)"),
    ("n_committee", r"위원회|심의회|협의회|위원장|위원은", "number of mentions of committees/councils (위원회, 심의회, 협의회)"),
    ("n_gov_actor", r"장관|청장|처장|시ㆍ도지사|시장ㆍ군수|구청장|국가는|지방자치단체|정부는|대통령", "number of mentions of government actors (장관, 청장, 시ㆍ도지사, 국가, 지방자치단체)"),
    ("n_private_actor", r"사업자|영업자|업자|하려는 자|받은 자|소유자|관리자|사용자|사업주|법인|종사자|누구든지", "number of mentions of private actors (사업자, 영업자, ~하려는 자, 소유자, 법인, 누구든지)"),
    ("n_delegation", r"대통령령으로 정|총리령으로 정|부령으로 정|고시|조례로 정", "number of delegations to lower rules (대통령령/부령으로 정, 고시, 조례)"),
    ("n_standard", r"기준|요건|자격|시설|장비|인력", "number of mentions of standards/requirements (기준, 요건, 자격, 시설, 장비, 인력)"),
    ("n_inspect", r"검사|조사|점검|출입|감독|단속", "number of mentions of inspection/investigation/supervision (검사, 조사, 점검, 감독)"),
    ("n_definition", r"말한다|이란|라 한다", "number of definitional expressions ('~이란', '~을 말한다', '~라 한다')"),
    ("n_plan", r"계획|시책|대책|종합|기본방향", "number of mentions of government plans/policies (계획, 시책, 대책)"),
    ("n_mutatis", r"준용|적용하지 아니|의제|본다", "number of legal-technique expressions (준용, 적용하지 아니, 의제, ~로 본다)"),
    ("n_period", r"이내|까지|부터|기간|기한", "number of time-limit expressions (이내, 까지, 기간, 기한)"),
    ("n_education", r"교육|훈련|시험|연수", "number of mentions of education/training/exams (교육, 훈련, 시험)"),
    ("n_record", r"기록|보존|비치|작성|표시|게시|공개", "number of mentions of record-keeping/labelling/disclosure (기록, 보존, 비치, 표시, 공개)"),
    ("n_table_form", r"별표|별지|서식", "number of references to annexed tables/forms (별표, 별지, 서식)"),
    ("n_budget_org", r"예산|회계|기금|정원|소속|직무|사무", "number of mentions of budget/organisation matters (예산, 회계, 기금, 정원, 직무, 사무)"),
]

# v2: 한 문장 안에서 "누가(주어) + 무엇을(의무/재량/처분)" 을 함께 본다
_GOV_S = r"(?:장관|청장|처장|위원회|시ㆍ도지사|도지사|시장|군수|구청장|국가|지방자치단체|정부|대통령|기관의 장|원장|교육감)(?:은|는|이|가)\s"
_PRIV_S = r"(?:(?:자|사업자|영업자|업자|소유자|관리자|사용자|사업주|법인|사람|종사자|기업|조합|협회|회사|의사|약사)(?:은|는|이|가)|누구든지)\s"
_GAP = r"[^.\n]{0,150}?"
_OBLIG = r"(?:[여아어해워라]야\s?(?:한다|하며|하고)|아니\s?된다|안\s?된다|할 수 없다|하지 못한다)"
PAIR_FEATURES = [  # (컬럼명, 정규식, 설명)
    ("n_priv_must", _PRIV_S + _GAP + _OBLIG, "number of sentences where a PRIVATE actor (사업자, ~하려는 자, 누구든지 ...) is the subject of an obligation/prohibition ('~하여야 한다', '~아니 된다')"),
    ("n_gov_must", _GOV_S + _GAP + _OBLIG, "number of sentences where a GOVERNMENT actor (장관, 청장, 시ㆍ도지사, 국가 ...) is the subject of an obligation ('~하여야 한다')"),
    ("n_gov_may", _GOV_S + _GAP + r"수 있다", "number of sentences where a GOVERNMENT actor is given discretion ('~할 수 있다')"),
    ("n_gov_order", _GOV_S + _GAP + r"(?:명할 수 있다|명하여야|취소할 수 있다|취소하여야|정지를 명|부과할 수 있다|부과하여야|부과ㆍ징수|제한할 수 있다|금지할 수 있다)", "number of sentences where a GOVERNMENT actor may order, cancel, suspend, restrict or impose charges"),
    ("n_gov_support", _GOV_S + _GAP + r"(?:지원|보조|육성|감면|융자|포상)[^.\n]{0,20}?수 있다", "number of sentences where a GOVERNMENT actor may support/subsidise ('지원할 수 있다')"),
    ("n_priv_may", _PRIV_S + _GAP + r"수 있다", "number of sentences where a PRIVATE actor is allowed to do something ('~할 수 있다', e.g. 신청/청구할 수 있다)"),
    ("n_obl_verb", r"받아야|갖추어야|신고하여야|등록하여야|제출하여야|준수하여야|지켜야|표시하여야|보고하여야|작성하여야|비치하여야|보존하여야|두어야|납부하여야|이수하여야|따라야", "number of concrete duty verbs (받아야, 갖추어야, 신고하여야, 등록하여야, 제출하여야, 준수하여야, 표시하여야, 납부하여야 ...)"),
    ("n_applicant", r"하려는 자|하려는 경우|받으려는|하고자 하는|하려면", "number of applicant constructions ('~하려는 자', '~받으려는', '~하려면')"),
    ("n_item_list", r"다음 각 호", "number of '다음 각 호' list introductions"),
    ("n_violation", r"위반하여|위반한|위반하는|따르지 아니|이행하지 아니", "number of mentions of violations/non-compliance (위반한, 이행하지 아니한)"),
]

_GOV = r"(?:장관|청장|처장|위원회|시ㆍ도지사|도지사|시장|군수|구청장|국가|지방자치단체|정부|대통령|기관의 장|원장|교육감)(?:은|는|이|가|\s?또는|와|과|ㆍ)"
_PRIV = r"(?:자|사업자|영업자|업자|소유자|관리자|사용자|사업주|법인|사람|종사자|의사|기업|단체|조합|협회|회사)(?:은|는|이|가)\s"


def _law_type(kind: pd.Series) -> pd.Series:
    out = pd.Series("부령", index=kind.index)
    out[kind == "법률"] = "법률"
    out[kind == "대통령령"] = "대통령령"
    out[kind == "총리령"] = "총리령"
    return out


def _title_category(title: pd.Series) -> pd.Series:
    out = pd.Series("기타", index=title.index)
    done = pd.Series(False, index=title.index)
    for name, pat in TITLE_CATEGORIES:
        m = title.str.contains(pat, regex=True) & ~done
        out[m] = name
        done |= m
    out[title == ""] = "제목 없음"
    return out


def _first_subject(body: pd.Series) -> pd.Series:
    head = body.str.slice(0, 120)
    gov = head.str.extract(f"({_GOV})")[0]
    priv = head.str.extract(f"({_PRIV})")[0]
    gpos = pd.Series([h.find(g) if isinstance(g, str) else 999 for h, g in zip(head, gov)], index=body.index)
    ppos = pd.Series([h.find(p) if isinstance(p, str) else 999 for h, p in zip(head, priv)], index=body.index)
    out = pd.Series("기타", index=body.index)
    out[(gpos < ppos)] = "행정기관"
    out[(ppos < gpos)] = "민간(사업자·개인 등)"
    out[head.str.contains("누구든지")] = "누구든지"
    return out


def _title_key(title: pd.Series) -> pd.Series:
    return title.str.replace(r"\s", "", regex=True)


def fit_title_te(title: pd.Series, y: pd.Series, m: float = 10.0) -> dict:
    """조문제목별 (건수, 규제 건수) - 학습 라벨에서만 계산한다."""
    agg = y.groupby(_title_key(title)).agg(["size", "sum"])
    agg = agg[(agg["size"] >= 2) & (agg.index != "")]
    return {"prior": float(y.mean()), "m": m, "map": {k: (int(n), int(sm)) for k, n, sm in agg.itertuples()}}


def apply_title_te(title: pd.Series, te: dict) -> list[float]:
    """평활한 규제 비율 = (규제 건수 + 전체비율*m) / (건수 + m). 처음 보는 제목은 전체 비율."""
    prior, m, mp = te["prior"], te["m"], te["map"]
    return [round((mp[k][1] + prior * m) / (mp[k][0] + m), 3) if k in mp else round(prior, 3) for k in _title_key(title)]


def build_table(df: pd.DataFrame, title_te: dict | None = None) -> pd.DataFrame:
    """common.prepare() 를 거친 DataFrame -> 표 피처 DataFrame (같은 index).

    df 는 법령별로 조문 순서대로 들어 있어야 한다(조문 위치·법령 단위 집계에 쓴다).
    """
    body = df["text"].str.replace(_RE_HEAD, "", regex=True)
    t = pd.DataFrame(index=df.index)
    # ---- v1 ----
    t["law_type"] = _law_type(df["kind"])
    first = df["dept"].str.split(",").str[0].str.strip()
    t["ministry"] = first.where(first.isin(TOP_MINISTRIES), "기타")
    lt = df["law"].str.extract(r"(시행령|시행규칙)$")[0].fillna("")
    t["law_name_type"] = np.where(lt != "", lt, np.where(df["law"].str.contains(r"(?:법|법률)$"), "법(본법)", "규정·규칙·령"))
    t["law_is_org_decree"] = np.where(df["law"].str.contains(r"직제|소속기관|정원|설치\s?및\s?운영|위원회 규정|사무"), "yes", "no")
    t["title_category"] = _title_category(df["title"])
    ch = df["chapter"]
    t["chapter_category"] = np.select(
        [ch == "", ch.str.contains("총칙"), ch.str.contains("벌칙"), ch.str.contains("보칙")],
        ["없음", "총칙", "벌칙", "보칙"], "기타")
    t["first_subject"] = _first_subject(body)
    t["n_char"] = body.str.len()
    t["n_paragraph"] = body.str.count(r"[①-⑳]")
    t["n_item"] = body.str.count(r"(?m)^\s*\d+(?:의\d+)?\.\s")
    for name, pat, _ in COUNT_FEATURES:
        t[name] = body.str.count(pat)
    # ---- v2 ----
    for name, pat, _ in PAIR_FEATURES:
        t[name] = body.str.count(pat)
    t["must_per_100char"] = (100 * t["n_must"] / t["n_char"].clip(lower=30)).round(2)
    t["article_no"] = pd.to_numeric(df["artno"].str.extract(r"제(\d+)조")[0], errors="coerce").fillna(0).astype(int)
    g = df.groupby("law", sort=False)
    size = g["law"].transform("size")
    t["law_n_articles"] = size
    t["article_position"] = (g.cumcount() / (size - 1).clip(lower=1)).round(2)
    priv = t["first_subject"].isin(["민간(사업자·개인 등)", "누구든지"]).astype(float)
    t["law_priv_subject_share"] = priv.groupby(df["law"], sort=False).transform("mean").round(2)
    t["law_priv_must_per_article"] = t["n_priv_must"].groupby(df["law"], sort=False).transform("mean").round(2)
    t["law_permit_per_article"] = (t["n_permit"] + t["n_register"]).groupby(df["law"], sort=False).transform("mean").round(2)
    t["law_sanction_per_article"] = (t["n_sanction"] + t["n_levy"]).groupby(df["law"], sort=False).transform("mean").round(2)
    # ---- v3 ----
    t["title_reg_rate"] = apply_title_te(df["title"], title_te) if title_te else np.nan
    return t


def _cats(col: str) -> list[str]:
    return {
        "law_type": ["법률", "대통령령", "총리령", "부령"],
        "ministry": TOP_MINISTRIES + ["기타"],
        "law_name_type": ["법(본법)", "시행령", "시행규칙", "규정·규칙·령"],
        "law_is_org_decree": ["yes", "no"],
        "title_category": [n for n, _ in TITLE_CATEGORIES] + ["제목 없음", "기타"],
        "chapter_category": ["없음", "총칙", "보칙", "벌칙", "기타"],
        "first_subject": ["행정기관", "민간(사업자·개인 등)", "누구든지", "기타"],
    }[col]


FEATURES: dict[str, tuple[str, str, list[str] | None]] = {
    "law_type": ("type of the statute the article belongs to (법률 = Act, 대통령령 = Presidential Decree, 총리령/부령 = ministerial rule)", "cat", _cats("law_type")),
    "ministry": ("ministry in charge of the statute", "cat", _cats("ministry")),
    "law_name_type": ("form of the statute name (Act itself, Enforcement Decree, Enforcement Rule, or other regulation)", "cat", _cats("law_name_type")),
    "law_is_org_decree": ("whether the statute name indicates a government organisation/staffing/committee rule (직제, 정원, 설치 및 운영 등)", "cat", _cats("law_is_org_decree")),
    "title_category": ("topic category of the article title", "cat", _cats("title_category")),
    "chapter_category": ("chapter the article is in (총칙 = general provisions, 보칙 = supplementary, 벌칙 = penalties, 없음 = statute has no chapters)", "cat", _cats("chapter_category")),
    "first_subject": ("grammatical subject of the article's first sentence", "cat", _cats("first_subject")),
    "n_char": ("length of the article body in characters", "num", None),
    "n_paragraph": ("number of paragraphs (항, ①②③...) in the article", "num", None),
    "n_item": ("number of numbered items (호, 1. 2. 3. ...) in the article", "num", None),
    **{name: (desc, "num", None) for name, _, desc in COUNT_FEATURES},
}
V1 = list(FEATURES)
FEATURES.update({
    **{name: (desc, "num", None) for name, _, desc in PAIR_FEATURES},
    "must_per_100char": ("obligation expressions per 100 characters of the article", "num", None),
    "article_no": ("article number (제N조 -> N)", "num", None),
    "law_n_articles": ("number of articles in the statute", "num", None),
    "article_position": ("relative position of the article within its statute (0 = first article, 1 = last article)", "num", None),
    "law_priv_subject_share": ("share of the statute's articles whose first-sentence subject is a private actor (0-1); high = a statute that addresses businesses/citizens", "num", None),
    "law_priv_must_per_article": ("average number of private-actor obligation sentences per article in the statute", "num", None),
    "law_permit_per_article": ("average number of permit/registration mentions per article in the statute", "num", None),
    "law_sanction_per_article": ("average number of sanction/charge mentions per article in the statute", "num", None),
})
V2 = list(FEATURES)
FEATURES["title_reg_rate"] = ("share of training-set articles with the same title that are registered regulations (0-1; equals the overall base rate when the title is new)", "num", None)
V3 = list(FEATURES)
FEATURES["text_score"] = ("score between 0 and 1 from a text classifier trained on the wording of other statutes' articles; higher = wording more similar to registered regulations", "num", None)
V4 = V2 + ["text_score"]
FEATURE_SETS = {"v1": V1, "v2": V2, "v3": V3, "v4": V4}


def describe(cols: list[str], hints: dict[str, str] | None = None) -> str:
    """프롬프트의 Features 항목. hints 가 있으면 컬럼별 학습 데이터 통계를 덧붙인다."""
    lines = []
    for c in cols:
        desc, kind, cats = FEATURES[c]
        if kind == "cat":
            line = f"- {c}: {desc} (categorical variable with categories [{', '.join(cats)}])"
        else:
            line = f"- {c}: {desc} (numerical variable)"
        if hints and c in hints:
            line += f"\n    [training-data statistics] {hints[c]}"
        lines.append(line)
    return "\n".join(lines)


def make_hints(table: pd.DataFrame, y: pd.Series, cols: list[str]) -> dict[str, str]:
    """컬럼별 학습 데이터 통계 문장 (범주별 규제 비율 / 클래스별 분위수)."""
    out = {}
    for c in cols:
        if FEATURES[c][1] == "cat":
            g = y.groupby(table[c]).agg(["mean", "size"]).sort_values("mean", ascending=False)
            out[c] = "share of 'yes' per category: " + ", ".join(f"{k} {m:.0%}" for k, m, n in g.itertuples() if n >= 50)
        else:
            q = {k: table.loc[y == v, c].quantile([0.25, 0.5, 0.75, 0.9]).round(2).tolist() for k, v in (("yes", 1), ("no", 0))}
            out[c] = (f"25/50/75/90th percentiles - yes: {q['yes']}, no: {q['no']}; "
                      f"share with value > 0 - yes: {(table.loc[y == 1, c] > 0).mean():.0%}, no: {(table.loc[y == 0, c] > 0).mean():.0%}")
    return out


def serialize(row: pd.Series, cols: list[str], answer: str) -> str:
    """논문 식(1): 'f1 is x1. ... fd is xd.\\nAnswer: y'"""
    return " ".join(f"{c} is {row[c]}." for c in cols) + f"\nAnswer: {answer}"


def load_table(refresh: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(정제된 조문 df, 표 피처 table) - index 가 서로 같다. 모든 피처 세트의 컬럼을 담는다."""
    df = load_data()
    if TABLE_CACHE.exists() and not refresh:
        t = pd.read_pickle(TABLE_CACHE)
        if len(t) == len(df) and set(FEATURES) <= set(t.columns):
            return df, t
    tr = df["split"] == "train"
    te_all = fit_title_te(df.loc[tr, "title"], df.loc[tr, "y"])
    t = build_table(df, te_all)
    # 학습 행은 자기 라벨이 섞이지 않도록 법령군 단위 5-fold 로 다시 계산 (out-of-fold)
    fold = df["fold"]
    for f in range(5):
        fit_m, app_m = tr & (fold != f), tr & (fold == f)
        t.loc[app_m, "title_reg_rate"] = apply_title_te(
            df.loc[app_m, "title"], fit_title_te(df.loc[fit_m, "title"], df.loc[fit_m, "y"]))
    import text_score
    t["text_score"] = text_score.compute(df)
    t.to_pickle(TABLE_CACHE)
    TITLE_TE_PATH.write_text(json.dumps(te_all, ensure_ascii=False), encoding="utf-8")
    return df, t


if __name__ == "__main__":  # python featllm/tabular.py -> 표 재생성 + 추가 피처 요약
    d, tb = load_table(refresh=True)
    y = d["y"]
    print(f"{len(tb):,}행 x {tb.shape[1]}컬럼  (v1 {len(V1)}, v2 {len(V2)}, v3 {len(V3)})")
    new = [c for c in FEATURES if c not in V1]
    s = pd.DataFrame({"mean(규제)": tb.loc[y == 1, new].mean(), "mean(비규제)": tb.loc[y == 0, new].mean(),
                      "nonzero%": (tb[new] > 0).mean() * 100}).round(2)
    print(s.to_string())
