"""把 tau-bench 的 4 份 historical_trajectories 压成能进仓库的 fixture。

为什么要压：原始 4 份文件共 **50 MB**（含完整 trajectory 文本），vendored 进仓库不现实；
而 `tests/test_offline_repro.py` 的断言只需要 `(task_id, trial, reward, 是否带 error)`。
每行四元组约 20 字节，1980 行合计约 50 KB —— 压完 CI 上无网络也能跑那些断言。

同时记下每个源文件的 sha256：`test_offline_repro.py` 在本机有原始语料时会比对，
保证这份 fixture 不是凭空造的，也不是过期的。

用法：
    python3 experiments/make_trajectories_fixture.py --tau-bench ~/eval-audit-corpus/tau-bench
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = REPO_ROOT / "tests" / "fixtures" / "trajectories.json"

FILES = [
    "sonnet-35-new-airline.json",
    "gpt-4o-airline.json",
    "sonnet-35-new-retail.json",
    "gpt-4o-retail.json",
]


def sha256_of(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tau-bench",
                    default=str(pathlib.Path.home() / "eval-audit-corpus" / "tau-bench"))
    args = ap.parse_args()
    traj = pathlib.Path(args.tau_bench).expanduser() / "historical_trajectories"

    out: dict = {}
    for name in FILES:
        path = traj / name
        if not path.exists():
            raise SystemExit(f"缺文件：{path}")
        rows = json.load(open(path))
        out[name] = {
            "sha256": sha256_of(path),
            "source_rows": len(rows),
            # [task_id, trial, reward, 1/0 表示 info 里有没有 error/traceback]
            "rows": [
                [
                    r["task_id"],
                    r["trial"],
                    r["reward"],
                    int(any(k in (r.get("info") or {}) for k in ("error", "traceback"))),
                ]
                for r in rows
            ],
        }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    print(f"写出 {OUT.relative_to(REPO_ROOT)}  {OUT.stat().st_size} 字节")
    for name, payload in out.items():
        err = sum(row[3] for row in payload["rows"])
        print(f"  {name}: rows={payload['source_rows']} error_rows={err} sha256={payload['sha256'][:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
