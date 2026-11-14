"""离线验证 tau-bench 那两处缺陷的数值后果 —— 不调模型，不花 API 钱。

为什么可以离线：`tau_bench/run.py` 的聚合逻辑是一个纯函数
`display_metrics(results: List[EnvRunResult])`（`tau_bench/run.py:180`），
它只读 `result.task_id / .trial / .reward`。所以只要有 results 列表，就能复算，
不需要真的跑模型。

三种材料，都不需要 API：

  A. 官方 `historical_trajectories/*.json` —— 就是真实 run 的 results 落地文件。
     用它回答「已发布的 leaderboard 数字会不会被分母漂移影响」。
  B. 把 `display_metrics` 的源码按 AST 取出来原样 exec —— 跑的是它的代码，不是我
     复写的版本。用 A 的数据喂两边，逐 k 对照，证明我的复刻与它同算法。
  C. 注入异常 —— 把某个任务的若干行换成 `reward=0.0, info={"error": ...}`，
     模拟「这个任务每次 API 都失败」。这是唯一能让缺陷咬人的条件：缺陷的后果
     只在 except 被触发、或某任务行数少于全局 max 时出现，而「顺利跑完」的 run
     永远不会满足这两条。所以复现 leaderboard 永远证明不了缺陷有后果。

用法：
    python3 experiments/tau_bench_offline.py --tau-bench ~/eval-audit-corpus/tau-bench
    python3 experiments/tau_bench_offline.py --tau-bench ... --inject retail 0
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import pathlib
import sys
from contextlib import redirect_stdout
from dataclasses import dataclass
from typing import Dict, List, Optional

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from scoreline.arithmetic import repo_pass_hat_k_strict, pass_hat_exceeding_one  # noqa: E402

# README 里 leaderboard 的公开数字（Pass^1..Pass^4），用来做第三方对照。
# 只收 historical_trajectories 目录里确实有对应文件的那几行。
README_LEADERBOARD = {
    "sonnet-35-new-airline.json": [0.460, 0.326, 0.263, 0.225],
    "gpt-4o-airline.json": [0.420, 0.273, 0.220, 0.200],
    "sonnet-35-new-retail.json": [0.692, 0.576, 0.509, 0.462],
    "gpt-4o-retail.json": [0.604, 0.491, 0.430, 0.383],
}


@dataclass
class Row:
    """`EnvRunResult` 的最小替身：`display_metrics` 只碰这三个字段。"""

    task_id: int
    trial: int
    reward: float
    info: dict


def load_rows(path: pathlib.Path) -> List[Row]:
    return [
        Row(task_id=r["task_id"], trial=r["trial"], reward=r["reward"], info=r.get("info") or {})
        for r in json.load(open(path))
    ]


def original_display_metrics(tau_bench: pathlib.Path):
    """把 `display_metrics` 的源码原样取出来 exec，返回可调用的函数。

    用 AST 定位而不是硬编码行号：上游随时会改行号，锚点应该是函数名。
    `exec` 里补三个名字（`List`/`EnvRunResult`/`comb`），因为被切的这一段脱离了
    模块顶部 import 的上下文。
    """
    source = (tau_bench / "tau_bench" / "run.py").read_text()
    tree = ast.parse(source)
    segment = None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "display_metrics":
            segment = ast.get_source_segment(source, node)
            break
    if segment is None:
        raise SystemExit("tau_bench/run.py 里找不到 display_metrics，上游结构变了")

    namespace: dict = {}
    exec(
        "from typing import List\n"
        "from math import comb\n"
        "class EnvRunResult: pass\n" + segment,
        namespace,
    )
    return namespace["display_metrics"]


def parse_display_output(captured: str) -> Dict[str, Dict[int, float]]:
    """从 `display_metrics` 的打印里取数 —— 它只 print，不返回 dict。"""
    avg = None
    pass_k: Dict[int, float] = {}
    for line in captured.splitlines():
        line = line.strip()
        if "Average reward:" in line:
            avg = float(line.split("Average reward:")[1].strip())
        elif line.startswith("k="):
            left, right = line.split(":", 1)
            pass_k[int(left.lstrip("k="))] = float(right.strip())
    if avg is None:
        raise AssertionError(f"没解析到平均分：{captured!r}")
    return {"avg_reward": avg, "pass_hat_k": pass_k}


def compute_original(fn, rows: List[Row]) -> Dict:
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(rows)
    return parse_display_output(buf.getvalue())


def compute_corrected(rows: List[Row], kmax: Optional[int] = None) -> Dict:
    """「记录里的 error 应该被单列」的算法：错误行既不进分子也不进分母。

    trial 数按**每个任务自己的行数**算（`n_i`），k > n_i 的任务在该 k 上不可算，
    从该 k 的平均里剔除 —— 而不是像上游那样把不存在的试验折成 0。
    """
    clean = [r for r in rows if not _is_error(r)]
    avg = sum(r.reward for r in clean) / len(clean) if clean else 0.0

    per_task: Dict[int, List[float]] = {}
    for r in clean:
        per_task.setdefault(r.task_id, []).append(r.reward)

    top = kmax or max((len(v) for v in per_task.values()), default=0)
    strict_rows = [(r.task_id, r.trial, r.reward) for r in clean]
    strict = repo_pass_hat_k_strict(strict_rows)
    # 只在「n_i >= k」的任务上平均：不可算的任务不参与，不是记 0。
    only_computable: Dict[int, float] = {}
    for k in range(1, top + 1):
        vals = []
        for rewards in per_task.values():
            n = len(rewards)
            if n < k:
                continue
            c = sum(1 for x in rewards if (1 - 1e-6) <= x <= (1 + 1e-6))
            vals.append(_comb_ratio(c, k, n))
        only_computable[k] = sum(vals) / len(vals) if vals else float("nan")
    return {
        "avg_reward": avg,
        "pass_hat_k": strict,
        "pass_hat_k_per_task_denominator": only_computable,
    }


def _is_error(row: Row) -> bool:
    return any(key in row.info for key in ("error", "traceback"))


def _comb_ratio(c: int, k: int, n: int) -> float:
    from math import comb

    return comb(c, k) / comb(n, k)


def report_official(tau_bench: pathlib.Path, fn) -> None:
    print("=" * 78)
    print("A. 官方 historical_trajectories 复算（这就是已发布那些数字的原始 results）")
    print("=" * 78)
    for name, claimed in README_LEADERBOARD.items():
        path = tau_bench / "historical_trajectories" / name
        if not path.exists():
            print(f"\n{name}: 文件不存在，跳过")
            continue
        rows = load_rows(path)
        got = compute_original(fn, rows)
        distinct_trials = len({r.trial for r in rows})
        per_task_n = {sum(1 for r in rows if r.task_id == t) for t in {r.task_id for r in rows}}
        errors = sum(1 for r in rows if _is_error(r))
        corrected = compute_corrected(rows, kmax=len(claimed))

        print(f"\n{name}  rows={len(rows)} tasks={len({r.task_id for r in rows})}")
        print(f"  每任务 trial 数 = {sorted(per_task_n)}，全局 distinct trials = {distinct_trials}"
              f"  -> {'两把分母尺同值' if per_task_n == {distinct_trials} else '两把尺会分叉'}")
        print(f"  info 里带 error/traceback 的行: {errors}"
              f"  -> {'本次 run 没有触发 except，A 类无实际后果' if errors == 0 else '有错误行被折叠进分数'}")
        cells = []
        for k in range(1, len(claimed) + 1):
            orig = got["pass_hat_k"].get(k)
            mine = corrected["pass_hat_k"].get(k)
            same = "=" if orig is not None and mine is not None and abs(orig - mine) < 1e-12 else "!"
            cells.append(f"k={k} {orig:.4f}{same}{mine:.4f}")
        print("  上游算法 vs 严格复刻（同数据）: " + " | ".join(cells))
        print(f"  README 公布: {claimed}")
        marks = []
        for k in range(1, len(claimed) + 1):
            d = got["pass_hat_k"][k] - claimed[k - 1]
            # README 给三位小数，差在半格（5e-4）以内算「同一批数」；
            # 恰好等于半格（0.2625 vs 0.263）属四舍五入边界，也算通过。
            marks.append(f"k={k} {d:+.4f}{'✓' if abs(d) <= 5e-4 + 1e-9 else '≠'}")
        print("  README vs 上游算法: " + ", ".join(marks))
        strict = repo_pass_hat_k_strict([(r.task_id, r.trial, r.reward) for r in rows])
        over = pass_hat_exceeding_one(strict)
        if over:
            print(f"  ⚠ 严格复刻在 k={over} 上 pass^k > 1，说明 trial 编号有重复（不是概率）")


def _inject(rows: List[Row], task_id: int, n_fail: int) -> List[Row]:
    """把某个任务的前 n_fail 行换成「API 报错」的行，其余原样保留。"""
    out: List[Row] = []
    seen = 0
    for r in rows:
        if r.task_id == task_id and seen < n_fail:
            seen += 1
            out.append(Row(task_id=r.task_id, trial=r.trial, reward=0.0,
                           info={"error": "RateLimitError: injected for offline repro",
                                 "traceback": "..."}))
        else:
            out.append(r)
    return out


def report_injection(tau_bench: pathlib.Path, fn, env: str, task_id: int, fail_trials: int) -> None:
    print("\n" + "=" * 78)
    print(f"C. 注入异常：{env} 的 task {task_id} 有调用失败"
          f"（reward=0.0, info={{'error': ...}}）—— 这是唯一能让缺陷咬人的条件")
    print("=" * 78)
    name = {"retail": "gpt-4o-retail.json", "airline": "gpt-4o-airline.json"}[env]
    rows = load_rows(tau_bench / "historical_trajectories" / name)
    per_task = sum(1 for r in rows if r.task_id == task_id)
    before = compute_original(fn, rows)

    for n_fail in sorted({fail_trials, per_task}):
        injected = _inject(rows, task_id, n_fail)
        after = compute_original(fn, injected)
        fixed = compute_corrected(injected)
        tag = "该任务每一次调用都失败" if n_fail >= per_task else f"该任务 {per_task} 次里失败 {n_fail} 次"
        print(f"\n  场景：{tag}")
        print(f"    上游 display_metrics（故障被算成答错）")
        print(f"      Average reward: {before['avg_reward']:.4f} -> {after['avg_reward']:.4f}"
              f"  ({after['avg_reward'] - before['avg_reward']:+.4f})")
        row_up, row_fix = [], []
        for k in sorted(before["pass_hat_k"]):
            b = before["pass_hat_k"][k]
            a = after["pass_hat_k"].get(k, float("nan"))
            f = fixed["pass_hat_k_per_task_denominator"].get(k, float("nan"))
            row_up.append(f"Pass^{k} {b:.4f}->{a:.4f} ({a - b:+.4f})")
            row_fix.append(f"Pass^{k} {b:.4f}->{f:.4f} ({f - b:+.4f})")
        print("      " + " | ".join(row_up))
        print(f"    修正算法（错误行不进分子分母，分母用该任务实际的 trial 数）")
        print(f"      Average reward: {before['avg_reward']:.4f} -> {fixed['avg_reward']:.4f}"
              f"  ({fixed['avg_reward'] - before['avg_reward']:+.4f})")
        print("      " + " | ".join(row_fix))

    print("\n  读法：上游把「基础设施故障」算成「模型这题不会」。整个任务全失败时，它给这个任务")
    print("  记 c=0、Pass^k=0，把一次 API 事故永久写进成绩单；部分失败时，它把失败那几次当答错，")
    print("  而修正算法只在有效 trial 上算。两者之差就是这个缺陷的代价 —— 它只在 except 被触发")
    print("  时出现，所以「顺利跑完复现 leaderboard」永远证明不了它有没有后果，只能人为注入。")


def report_bulk(tau_bench: pathlib.Path, fn, env: str, n_tasks: int) -> None:
    """把 n_tasks 个任务整轮打成故障，看整体偏差被放大到什么程度。

    单任务故障只挪动千分位，容易被读成「无所谓」。真实场景是评估跑到一半网关抖动，
    一批任务全挂 —— 那时偏差才进入会影响结论的量级。
    """
    print("\n" + "=" * 78)
    print(f"D. 放大：{env} 有 {n_tasks} 个任务整轮失败（全网关抖动那种）")
    print("=" * 78)
    name = {"retail": "gpt-4o-retail.json", "airline": "gpt-4o-airline.json"}[env]
    rows = load_rows(tau_bench / "historical_trajectories" / name)
    task_ids = sorted({r.task_id for r in rows})[:n_tasks]
    per_task = {t: sum(1 for r in rows if r.task_id == t) for t in task_ids}

    injected = rows
    for t in task_ids:
        injected = _inject(injected, t, per_task[t])

    before = compute_original(fn, rows)
    after = compute_original(fn, injected)
    fixed = compute_corrected(injected)

    print(f"  受影响任务 {n_tasks} / {len({r.task_id for r in rows})}"
          f"（{n_tasks / len({r.task_id for r in rows}):.1%}），"
          f"这些任务原本的成功次数 c = {sorted(_c(rows, t, per_task[t]) for t in task_ids)}")
    print(f"\n  {'指标':<18}{'原始':>9}{'上游(故障算答错)':>18}{'修正(剔除故障)':>16}{'上游偏差':>11}")
    print(f"  {'Average reward':<18}{before['avg_reward']:>9.4f}"
          f"{after['avg_reward']:>18.4f}{fixed['avg_reward']:>16.4f}"
          f"{after['avg_reward'] - before['avg_reward']:>+11.4f}")
    for k in sorted(before["pass_hat_k"]):
        b = before["pass_hat_k"][k]
        a = after["pass_hat_k"].get(k, float("nan"))
        f = fixed["pass_hat_k_per_task_denominator"].get(k, float("nan"))
        print(f"  Pass^{k:<13}{b:>9.4f}{a:>18.4f}{f:>16.4f}{a - b:>+11.4f}")

    worst = max(abs(after["pass_hat_k"][k] - before["pass_hat_k"][k]) for k in before["pass_hat_k"])
    print(f"\n  最大偏差 {worst:.4f}。上游把 {n_tasks} 个任务的 API 事故记成 {n_tasks} 个任务不会做，"
          f"于是每个 Pass^k 都被压低。")
    print("\n  ⚠ 「修正」那一列不能直接当新 headline：剔除故障任务会顺手把原本就失败的任务也剔掉，")
    print("  分数反而被抬高（这一栏里就高于原始值）。正确做法是连着覆盖率一起报，例如")
    total = len({r.task_id for r in rows})
    print(f"  「Pass^1 = {fixed['pass_hat_k_per_task_denominator'][1]:.4f} on {total - n_tasks}/{total} tasks，"
          f"另有 {n_tasks} 个任务因基础设施故障无读数」，而不是拿它替换掉 headline。")
    print("  两列一起读才说明白：上游的偏差 = 「把事故算成能力差」；简单剔除的偏差 = 「把坏样本删掉」。")


def _c(rows: List[Row], task_id: int, n: int) -> int:
    return sum(1 for r in rows if r.task_id == task_id and (1 - 1e-6) <= r.reward <= (1 + 1e-6))


def main() -> int:
    ap = argparse.ArgumentParser(description="离线复算 tau-bench 的聚合缺陷（零 API 成本）")
    ap.add_argument("--tau-bench", default=str(pathlib.Path.home() / "eval-audit-corpus" / "tau-bench"))
    ap.add_argument("--inject", nargs=2, metavar=("ENV", "TASK_ID"), default=["retail", "0"],
                    help="注入异常的环境与任务号，默认 retail 0")
    ap.add_argument("--fail-trials", type=int, default=2,
                    help="该任务有多少次调用失败，默认 2")
    ap.add_argument("--bulk-tasks", type=int, default=10,
                    help="放大场景里整轮失败的任务数，默认 10")
    ap.add_argument("--skip-injection", action="store_true")
    args = ap.parse_args()

    root = pathlib.Path(args.tau_bench).expanduser()
    if not (root / "tau_bench" / "run.py").exists():
        raise SystemExit(f"找不到 {root}/tau_bench/run.py，用 --tau-bench 指到 tau-bench 仓库根目录")

    fn = original_display_metrics(root)
    report_official(root, fn)
    if not args.skip_injection:
        env, task_id = args.inject
        report_injection(root, fn, env, int(task_id), args.fail_trials)
        report_bulk(root, fn, env, args.bulk_tasks)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
