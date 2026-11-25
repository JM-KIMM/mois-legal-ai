"""평가(test) 조문의 규제확률 분포를 실제 라벨별로 그린다.

    python featllm/plot_distribution.py                 # outputs/predictions.csv 의 prob 컬럼
    python featllm/plot_distribution.py prob_tfidf "원문 TF-IDF"
    python featllm/plot_distribution.py score "BERT" bert_predictions.csv   # 다른 결과 파일

위 칸 = 실제 규제 조문, 아래 칸 = 실제 비규제 조문. 막대 높이는 그 라벨 안에서의 비율(%).
"""
from __future__ import annotations

import sys

import matplotlib
import numpy as np
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from common import OUT_DIR  # noqa: E402

SURFACE, INK, INK2, MUTED = "#fcfcfb", "#0b0b0b", "#52514e", "#898781"
COLORS = {"규제": "#eb6834", "비규제": "#2a78d6"}  # 기본 범주형 팔레트 2번(주황), 1번(파랑)


def main() -> None:
    col = sys.argv[1] if len(sys.argv) > 1 else "prob"
    name = sys.argv[2] if len(sys.argv) > 2 else "FeatLLM"
    d = pd.read_csv(OUT_DIR / (sys.argv[3] if len(sys.argv) > 3 else "predictions.csv"))
    d = d[d.split == "test"]
    plt.rcParams["font.family"] = ["Malgun Gothic", "sans-serif"]
    plt.rcParams["axes.unicode_minus"] = False
    edges = np.linspace(0, 1, 21)
    fig, axes = plt.subplots(2, 1, figsize=(8, 5.6), sharex=True, facecolor=SURFACE)
    for ax, (label, yv) in zip(axes, (("규제", 1), ("비규제", 0))):
        p = d.loc[d.y == yv, col].to_numpy()
        share = np.histogram(p, edges)[0] / len(p) * 100
        ax.bar(edges[:-1] + 0.025, share, width=0.044, color=COLORS[label], linewidth=0)
        ax.set_facecolor(SURFACE)
        for s in ("top", "right", "left"):
            ax.spines[s].set_visible(False)
        ax.spines["bottom"].set_color(MUTED)
        ax.grid(axis="y", color="#e6e5e0", linewidth=0.8)
        ax.set_axisbelow(True)
        ax.tick_params(colors=MUTED, length=0, labelsize=9)
        ax.set_ylabel("해당 라벨 내 비율 (%)", color=INK2, fontsize=9)
        ax.set_title(f"실제 {label} 조문 {len(p):,}건   ·   확률 중앙값 {np.median(p):.2f}, 0.5 이상 {np.mean(p >= 0.5):.0%}",
                     loc="left", color=INK, fontsize=10.5)
        top = int(np.argmax(share))
        ax.annotate(f"{share[top]:.0f}%", (edges[top] + 0.025, share[top]), ha="center", va="bottom",
                    fontsize=9, color=INK2, xytext=(0, 2), textcoords="offset points")
    axes[1].set_xlabel("모델이 준 규제확률", color=INK2, fontsize=10)
    axes[1].set_xticks(np.linspace(0, 1, 11))
    fig.suptitle(f"{name}: 평가 조문의 규제확률 분포", x=0.065, ha="left", color=INK, fontsize=13, fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    out = OUT_DIR / f"prob_distribution_{col}.png"
    fig.savefig(out, dpi=150, facecolor=SURFACE)
    print(f"저장: {out}")
    for yv, label in ((1, "규제"), (0, "비규제")):
        p = d.loc[d.y == yv, col]
        q = p.quantile([0.1, 0.25, 0.5, 0.75, 0.9]).round(3).tolist()
        print(f"  실제 {label}: 10/25/50/75/90 분위 {q}")


if __name__ == "__main__":
    main()
