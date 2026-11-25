"""규제정보포털(better.go.kr) '중앙부처 규제현황' 목록을 받아 조문별 아이콘 표를 만든다.

    python featllm/crawl_portal.py            # outputs/portal_articles.csv 생성

아이콘: 규 = 규제조문, 위 = 규제를 위임한 조문, 국 = 근거가 국제조약인 조문
법령종류(basis): 01 법률, 02 시행령, 03 시행규칙, 04 행정규칙, 05 조약
"""
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from urllib.parse import quote

import pandas as pd

from common import OUT_DIR

URL = "https://www.better.go.kr/ba.rgst.MiniRegulNLawSlPL"
RAW_DIR = OUT_DIR / "portal_raw"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
ITEM = re.compile(
    r"class=\"btn xsm mark mark-\d\"[^>]*onclick=\"f_cardPop\('(\d+)','(\d+)'\)[^>]*>([^<]*)<"
    r".*?f_(?:LawInfoKr|lawInfoLink4)\('([^']*)','(\d+)','([^']*)'\)[^>]*>\s*([^<]*?)\s*<", re.S)


def fetch(page: int, row_count: int = 10) -> str:
    out = RAW_DIR / f"page_{page:03d}.html"
    if out.exists():
        html = out.read_text(encoding="utf-8", errors="replace")
        if "f_cardPop('" in html:
            return html
    # Windows 인증서 폐기 확인 오류를 피하려고 curl --ssl-no-revoke 사용. 부처 조건이 없으면 목록이 오지 않는다.
    for attempt in range(3):
        subprocess.run(["curl", "-sL", "--ssl-no-revoke", "-m", "180", "-A", UA,
                        "-d", "sch_under_mini_nm=" + quote("전체"), "-d", "sch_keyword=",
                        "-d", f"pageNo={page}", "-d", f"targetRow={1 + (page - 1) * row_count}",
                        "-d", f"rowCount={row_count}", "-d", "minilist_yn=N", URL, "-o", str(out)], check=False)
        time.sleep(1.0)
        html = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
        if "f_cardPop('" in html:
            return html
        time.sleep(3 * (attempt + 1))
    raise SystemExit(f"page {page}: 목록을 받지 못했습니다.")


def parse(html: str, page: int) -> list[dict]:
    i = html.find("아이콘 안내")
    body = html[i:html.find("<!-- paging", i)]
    rows = []
    for ref, renew, icon, law, basis, provi, label in ITEM.findall(body):
        m = re.match(r"(\d+)조(?:의(\d+))?", provi)
        art = (f"제{m.group(1)}조" + (f"의{m.group(2)}" if m.group(2) else "")) if m else ""
        title = label[label.find("(") + 1:label.rfind(")")] if "(" in label else ""
        rows.append({"page": page, "icon": icon.strip(), "basis": basis, "law": law.strip(), "조문번호": art,
                     "portal_title": title.strip(), "ref_no": ref, "ref_renew_no": renew})
    return rows


def main() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    first = fetch(1)
    last = max(map(int, re.findall(r"goPage\((\d+)\)", first)))
    rows = parse(first, 1)
    for p in range(2, last + 1):
        rows += parse(fetch(p), p)
        if p % 10 == 0:
            print(f"page {p}/{last}  누적 {len(rows)}건", flush=True)
    df = pd.DataFrame(rows)
    df.to_csv(OUT_DIR / "portal_articles.csv", index=False, encoding="utf-8-sig")
    print(f"완료: {last}페이지, {len(df)}건 -> outputs/portal_articles.csv")
    print(df.groupby(["icon", "basis"]).size().unstack(fill_value=0))


if __name__ == "__main__":
    main()
