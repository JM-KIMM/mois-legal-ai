"""LLM 이 만든 변환 함수(extracting_features_<class>)를 검사·실행해 이진 피처로 바꾼다."""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

CLASSES = ["no", "yes"]  # y = 0(비규제), 1(규제)
ALLOWED_IMPORTS = {"re", "numpy", "pandas", "math"}
FORBIDDEN_NAMES = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars",
                   "getattr", "setattr", "delattr", "input", "breakpoint", "os", "sys",
                   "subprocess", "shutil", "pathlib", "socket", "requests", "urllib"}
FORBIDDEN_ATTRS = {"to_csv", "to_pickle", "to_excel", "to_json", "to_parquet", "read_csv",
                   "read_pickle", "read_excel", "eval", "query", "system", "popen"}


def check_code(code: str) -> None:
    """exec 전에 하는 정적 검사 (허용되지 않은 import/호출이면 ValueError)."""
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_IMPORTS:
                    raise ValueError(f"허용되지 않은 import: {a.name}")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED_IMPORTS:
                raise ValueError(f"허용되지 않은 import: {node.module}")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            raise ValueError(f"허용되지 않은 이름: {node.id}")
        elif isinstance(node, ast.Attribute) and (node.attr.startswith("__") or node.attr in FORBIDDEN_ATTRS):
            raise ValueError(f"허용되지 않은 속성: {node.attr}")


def compile_function(code: str):
    """<start>…<end> 안의 함수 코드를 exec 해서 함수 객체를 돌려준다 (논문 3.2)."""
    check_code(code)
    ns: dict = {"pd": pd, "np": np, "re": re}
    exec(compile(code, "<llm-function>", "exec"), ns)  # noqa: S102 - check_code 로 사전 검사
    fns = [v for k, v in ns.items() if k.startswith("extracting_features") and callable(v)]
    if len(fns) != 1:
        raise ValueError("extracting_features_* 함수가 정확히 하나 있어야 합니다.")
    return fns[0]


def run_function(code: str, table: pd.DataFrame) -> tuple[np.ndarray, list[str]]:
    """함수를 표에 적용 -> (n_rows x n_rules) 0/1 행렬, 규칙(컬럼) 이름."""
    # 생성 코드가 인덱스를 새로 만드는 경우가 있어, 항상 0..n-1 인덱스로 넣는다
    out = compile_function(code)(table.reset_index(drop=True))
    if not isinstance(out, pd.DataFrame) or len(out) != len(table) or out.shape[1] == 0:
        raise ValueError("함수 출력이 입력과 행 수가 같은 DataFrame 이 아닙니다.")
    z = out.fillna(0).astype(int).to_numpy()
    if not np.isin(z, (0, 1)).all():
        raise ValueError("함수 출력에 0/1 이 아닌 값이 있습니다.")
    return z.astype(np.int8), [str(c) for c in out.columns]


def trial_files(rule_dir: Path) -> list[Path]:
    return sorted(Path(rule_dir).glob("trial_*.json"), key=lambda p: int(re.findall(r"\d+", p.stem)[-1]))


def load_trial(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def apply_trial(trial: dict, table: pd.DataFrame) -> dict[str, np.ndarray]:
    """trial 의 두 클래스 함수를 적용 -> {'no': Z_no, 'yes': Z_yes}"""
    return {c: run_function(trial["functions"][c], table)[0] for c in CLASSES}
