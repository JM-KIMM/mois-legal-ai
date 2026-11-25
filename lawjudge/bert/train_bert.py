"""한국어 인코더(skt/A.X-Encoder-base, ModernBERT 구조) 미세조정으로 규제/비규제 분류.

    python -u bert/train_bert.py --epochs 3

- 조문을 자르지 않는다. 가장 긴 조문(약 15,800토큰)도 모델 한도 16,384 토큰 안에 통째로 들어간다.
- 입력 = "법령명 | 법령구분 | 소관부처 | 장절 \\n 조문제목 \\n 조문원문(개정이력 태그 제거)"
- 분할은 featllm 과 같은 법령군 단위 train/val/test.
- 8GB GPU 용: 길이가 비슷한 조문끼리 묶어 배치의 (조문 수 x 최대 길이) 를 토큰 예산 이하로 맞추고,
  3,000토큰이 넘는 배치만 gradient checkpointing 을 켜서 메모리를 줄인다. fp16 자동 혼합정밀.
결과: outputs/bert_model/ (검증 AUROC 최고 시점), outputs/bert_predictions.csv, outputs/bert_train.log
"""
from __future__ import annotations

import argparse
import pickle
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import average_precision_score, roc_auc_score
from transformers import AutoModelForSequenceClassification, AutoTokenizer, get_linear_schedule_with_warmup

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "featllm"))
from common import OUT_DIR, load_data  # noqa: E402

MODEL_NAME = "skt/A.X-Encoder-base"
MAX_TOKENS = 16384
TOKEN_CACHE = OUT_DIR / "bert_tokens.pkl"
LOG_PATH = OUT_DIR / "bert_train.log"


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def build_text(df: pd.DataFrame) -> list[str]:
    head = df["law"] + " | " + df["kind"] + " | " + df["dept"] + " | " + df["chapter"].where(df["chapter"] != "", "-")
    return (head + "\n" + df["title"].where(df["title"] != "", "-") + "\n" + df["text"]).tolist()


def tokenize(df: pd.DataFrame, tok) -> list[list[int]]:
    if TOKEN_CACHE.exists():
        ids = pickle.loads(TOKEN_CACHE.read_bytes())
        if len(ids) == len(df):
            return ids
    ids = tok(build_text(df), add_special_tokens=True, truncation=False)["input_ids"]
    longest = max(map(len, ids))
    if longest > MAX_TOKENS:  # 자르지 않는 것이 원칙이므로, 넘는 조문이 있으면 조용히 자르지 않고 멈춘다
        raise SystemExit(f"가장 긴 조문이 {longest}토큰으로 모델 한도 {MAX_TOKENS}를 넘습니다.")
    TOKEN_CACHE.write_bytes(pickle.dumps(ids))
    return ids


def make_batches(idx: np.ndarray, lens: np.ndarray, budget: int, max_bs: int, rng=None) -> list[np.ndarray]:
    """길이순으로 묶어 (조문 수 x 배치 내 최대 길이) <= budget 인 배치를 만든다. rng 가 있으면 순서를 섞는다."""
    key = lens[idx].astype(np.float64)
    if rng is not None:
        key = key * rng.uniform(0.9, 1.1, len(idx))  # 매 epoch 배치 구성이 조금씩 달라지게
    order = idx[np.argsort(key, kind="stable")]
    batches, cur, cur_max = [], [], 0
    for i in order:
        m = max(cur_max, int(lens[i]))
        if cur and (m * (len(cur) + 1) > budget or len(cur) >= max_bs):
            batches.append(np.array(cur))
            cur, m = [], int(lens[i])
        cur.append(i)
        cur_max = m
    if cur:
        batches.append(np.array(cur))
    if rng is not None:
        rng.shuffle(batches)
    return batches


def collate(batch: np.ndarray, ids: list[list[int]], pad_id: int):
    L = max(len(ids[i]) for i in batch)
    x = torch.full((len(batch), L), pad_id, dtype=torch.long)
    a = torch.zeros((len(batch), L), dtype=torch.long)
    for r, i in enumerate(batch):
        x[r, :len(ids[i])] = torch.tensor(ids[i])
        a[r, :len(ids[i])] = 1
    return x.cuda(non_blocking=True), a.cuda(non_blocking=True)


@torch.no_grad()
def predict(model, idx: np.ndarray, ids, lens, pad_id: int, budget: int = 20000) -> np.ndarray:
    model.eval()
    out = np.zeros(len(lens), dtype=np.float32)
    for b in make_batches(idx, lens, budget, 128):
        x, a = collate(b, ids, pad_id)
        with torch.autocast("cuda", dtype=torch.float16):
            logits = model(input_ids=x, attention_mask=a).logits.float()
        out[b] = torch.softmax(logits, dim=-1)[:, 1].cpu().numpy()
    return out[idx]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--lr", type=float, default=3e-5)
    ap.add_argument("--budget", type=int, default=5000, help="배치당 토큰 예산 (조문 수 x 최대 길이)")
    ap.add_argument("--max-bs", type=int, default=32)
    ap.add_argument("--limit", type=int, default=0, help="시험용: 학습 조문 수 제한")
    args = ap.parse_args()

    torch.manual_seed(0)
    rng = np.random.default_rng(0)
    df = load_data()
    y = df["y"].to_numpy()
    tok = AutoTokenizer.from_pretrained(MODEL_NAME)
    ids = tokenize(df, tok)
    lens = np.array([len(x) for x in ids])
    tr, va, te = [np.flatnonzero((df["split"] == s).to_numpy()) for s in ("train", "val", "test")]
    if args.limit:
        tr = rng.choice(tr, args.limit, replace=False)
    log(f"조문 {len(df):,}건 (train {len(tr):,} / val {len(va):,} / test {len(te):,}), "
        f"토큰 길이 평균 {lens.mean():.0f}, 최대 {lens.max():,} - 자르지 않음")

    model = AutoModelForSequenceClassification.from_pretrained(
        MODEL_NAME, num_labels=2, reference_compile=False, dtype=torch.float32).cuda()
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    # 섞은 배치는 섞지 않은 배치보다 수가 많으므로, 실제로 쓸 epoch 별 배치를 미리 만들어 전체 step 을 센다
    epoch_batches = [make_batches(tr, lens, args.budget, args.max_bs, rng) for _ in range(args.epochs)]
    total = sum(map(len, epoch_batches))
    sched = get_linear_schedule_with_warmup(opt, int(0.06 * total), total)
    scaler = torch.amp.GradScaler("cuda")
    yt = torch.tensor(y, dtype=torch.long)
    best, step, t0 = -1.0, 0, time.time()
    for ep in range(args.epochs):
        model.train()
        batches = epoch_batches[ep]
        run_loss, run_n = 0.0, 0
        for b in batches:
            long_batch = int(lens[b].max()) > 3000
            if long_batch:
                model.gradient_checkpointing_enable()
            x, a = collate(b, ids, tok.pad_token_id)
            with torch.autocast("cuda", dtype=torch.float16):
                logits = model(input_ids=x, attention_mask=a).logits.float()
            # 배치 크기가 달라도 조문 하나의 비중이 같도록 합계를 고정값으로 나눈다
            loss = torch.nn.functional.cross_entropy(logits, yt[b].cuda(), reduction="sum") / 16
            opt.zero_grad(set_to_none=True)
            scaler.scale(loss).backward()
            scaler.unscale_(opt)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            scaler.step(opt)
            scaler.update()
            sched.step()
            if long_batch:
                model.gradient_checkpointing_disable()
            run_loss += float(loss) * 16
            run_n += len(b)
            step += 1
            if step % 500 == 0:
                el = time.time() - t0
                log(f"epoch {ep + 1} step {step}/{total} loss {run_loss / run_n:.4f} "
                    f"경과 {el / 60:.0f}분, 남은 학습 약 {el / step * (total - step) / 60:.0f}분")
                run_loss, run_n = 0.0, 0
        pv = predict(model, va, ids, lens, tok.pad_token_id)
        auc, apv = roc_auc_score(y[va], pv), average_precision_score(y[va], pv)
        log(f"epoch {ep + 1} 끝: val AUROC {auc:.4f}, AP {apv:.4f}")
        if auc > best:
            best = auc
            model.save_pretrained(OUT_DIR / "bert_model")
            tok.save_pretrained(OUT_DIR / "bert_model")
            log("  -> 지금까지 최고, outputs/bert_model 저장")

    model = AutoModelForSequenceClassification.from_pretrained(
        OUT_DIR / "bert_model", dtype=torch.float32).cuda()
    out = df[["법령ID", "law", "조문번호", "title", "split", "y"]].copy()
    out["score"] = np.nan
    for name, idx in (("val", va), ("test", te)):
        p = predict(model, idx, ids, lens, tok.pad_token_id)
        out.loc[idx, "score"] = p
        log(f"최종 {name}: AUROC {roc_auc_score(y[idx], p):.4f}, AP {average_precision_score(y[idx], p):.4f}")
    out[out["score"].notna()].to_csv(OUT_DIR / "bert_predictions.csv", index=False, encoding="utf-8-sig")
    log(f"완료. 총 {(time.time() - t0) / 60:.0f}분. 저장: outputs/bert_predictions.csv")


if __name__ == "__main__":
    main()
