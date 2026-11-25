"""규제 분류모델(BERT) 채점 서버. LawJudge 가 조문마다 규제확률을 물어본다.

    python -X utf8 bert/serve_bert.py [--port 8765]

- 확률만 돌려준다 (0/1 로 자르지 않는다). 조문은 자르지 않는다: 모델 한도(16,384토큰)를 넘으면 채점하지 않고 사유를 돌려준다.
- prob  = 검증 조문으로 보정한 규제확률 (outputs/bert_calibration.json)
  band  = 그 확률 구간에 든 검증 조문의 실제 규제 비율 (outputs/bert_bands.json)
- 학습 때 입력은 "법령명 | 법령종류 | 소관부처 | 장" + 조문제목 + 조문원문이었다. LawJudge 는 법령명·제목·원문만 주므로
  법령종류·소관부처는 학습 데이터의 법령 목록(outputs/law_meta.json)에서 찾고, 없는 법령이면 법령명으로 추정한다.

POST /score  {"items": [{"law": "...", "title": "...", "text": "...", "kind"?, "dept"?, "chapter"?}]}
          -> {"results": [{"prob": 0.03, "score": 0.01, "band": {...}, "tokens": 512, "meta": "known"} | {"error": "..."}]}
GET  /health -> {"ok": true, "device": "cuda"}
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

OUT_DIR = Path(__file__).resolve().parent.parent / "outputs"
MAX_TOKENS = 16384
LOCK = threading.Lock()
STATE: dict = {}


def build_law_meta() -> dict:
    """법령명 -> [법령종류, 소관부처]. 학습 데이터 캐시에서 한 번 만들어 저장한다 (라벨은 쓰지 않는다)."""
    path = OUT_DIR / "law_meta.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "featllm"))
    from common import load_data
    df = load_data(keep_dropped=True)
    meta = {law: [g["kind"].mode().iat[0], g["dept"].mode().iat[0]] for law, g in df.groupby("law")}
    path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return meta


def law_meta(law: str, meta: dict) -> tuple[str, str, str]:
    """(법령종류, 소관부처, 출처). 출처: known = 법령 목록에 있음, parent = 모법에서 추정, guessed = 법령명만으로 추정."""
    law = re.sub(r"\s+", " ", law or "").strip()
    if law in meta:
        return meta[law][0], meta[law][1], "known"
    for suffix, kind in ((" 시행규칙", None), (" 시행령", "대통령령")):
        if law.endswith(suffix):
            parent = meta.get(law[: -len(suffix)]) or meta.get(law[: -len(suffix)] + " 시행령")
            if parent:
                dept = parent[1]
                return kind or (dept.split(",")[0] + "령" if dept else "부령"), dept, "parent"
            return kind or "부령", "", "guessed"
    return ("대통령령" if re.search(r"(규정|령)$", law) else "법률"), "", "guessed"


def input_text(item: dict, meta: dict) -> tuple[str, str]:
    kind, dept, source = law_meta(item.get("law") or "", meta)
    kind, dept = item.get("kind") or kind, item.get("dept") or dept
    if item.get("kind") and item.get("dept"):
        source = "given"
    head = " | ".join([(item.get("law") or "").strip(), kind, dept, (item.get("chapter") or "").strip() or "-"])
    return head + "\n" + ((item.get("title") or "").strip() or "-") + "\n" + (item.get("text") or "").strip(), source


def load() -> None:
    try:
        tok = AutoTokenizer.from_pretrained(OUT_DIR / "bert_model")
    except ValueError:
        # Saved by transformers 5 ("TokenizersBackend"), which 4.x does not know: build the same fast
        # tokenizer straight from tokenizer.json and the special tokens in tokenizer_config.json.
        from transformers import PreTrainedTokenizerFast
        conf = json.loads((OUT_DIR / "bert_model" / "tokenizer_config.json").read_text(encoding="utf-8"))
        special = {k: conf[k] for k in ("bos_token", "eos_token", "unk_token", "sep_token", "pad_token", "cls_token", "mask_token") if conf.get(k)}
        tok = PreTrainedTokenizerFast(tokenizer_file=str(OUT_DIR / "bert_model" / "tokenizer.json"),
                                      model_max_length=conf.get("model_max_length", MAX_TOKENS), **special)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    # float32 is the saved weights' type; no dtype argument, so older transformers releases load it too
    model = AutoModelForSequenceClassification.from_pretrained(OUT_DIR / "bert_model").float().to(device).eval()
    cal = json.loads((OUT_DIR / "bert_calibration.json").read_text(encoding="utf-8"))
    bands = json.loads((OUT_DIR / "bert_bands.json").read_text(encoding="utf-8"))
    STATE.update(tok=tok, model=model, device=device, cal=(np.array(cal["x"]), np.array(cal["y"])), bands=bands,
                 meta=build_law_meta())


def score_one(item: dict) -> dict:
    if not str(item.get("text") or "").strip():
        return {"error": "조문 원문이 비어 있습니다."}
    text, source = input_text(item, STATE["meta"])
    ids = STATE["tok"](text, add_special_tokens=True, truncation=False)["input_ids"]
    if len(ids) > MAX_TOKENS:  # 자르지 않는다
        return {"error": f"조문이 {len(ids):,}토큰으로 분류모델 한도({MAX_TOKENS:,}토큰)를 넘어 채점하지 않았습니다.", "tokens": len(ids)}
    x = torch.tensor([ids], device=STATE["device"])
    with LOCK, torch.no_grad():
        if STATE["device"] == "cuda":
            with torch.autocast("cuda", dtype=torch.float16):
                logits = STATE["model"](input_ids=x, attention_mask=torch.ones_like(x)).logits.float()
        else:
            logits = STATE["model"](input_ids=x, attention_mask=torch.ones_like(x)).logits.float()
    score = float(torch.softmax(logits, dim=-1)[0, 1])
    prob = float(np.interp(score, *STATE["cal"]))
    band = next((b for b in STATE["bands"] if b["lo"] <= prob < b["hi"]), STATE["bands"][-1])
    return {"prob": round(prob, 4), "score": round(score, 4), "band": band, "tokens": len(ids), "meta": source}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._send(200, {"ok": True, "device": STATE["device"]}) if self.path == "/health" else self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        if self.path != "/score":
            return self._send(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8"))
            results = []
            for item in body["items"]:
                try:
                    results.append(score_one(item))
                except Exception as error:  # 한 조문의 실패(예: GPU 메모리 부족)가 나머지를 막지 않게
                    if STATE["device"] == "cuda":
                        torch.cuda.empty_cache()
                    results.append({"error": "채점 실패: " + (str(error) or type(error).__name__)[:200]})
            self._send(200, {"results": results})
        except Exception as error:
            self._send(400, {"error": (str(error) or type(error).__name__)[:300]})

    def log_message(self, *args) -> None:  # 조문 내용이 로그에 남지 않게
        pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    load()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)  # 이 PC 안에서만 접속
    print(f"규제 분류모델 서버: http://127.0.0.1:{args.port} ({STATE['device']})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
