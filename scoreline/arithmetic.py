"""分母漂移的算术后果，可独立复算。

三把尺：
  repo_pass_hat_k        旧版近似——全局 **行数最大值** 当每任务分母。trial 稠密时与仓库一致，
                         但 `run.py:184` 用的是 `len(set(trial))`，两者不是同一把尺（见下）。
  repo_pass_hat_k_strict 严格复刻 `run.py:184-199`——分母是 **去重后的 trial 个数**。
                         重复 trial 落盘时它与行数尺分叉，且能算出 pass^k > 1。
  per_task_pass_hat_k    每任务用自己的 n_i；n_i < k 时记 None（「不可算」），不折成 0。

两把「仓库尺」在 trial 编号稠密且不重复时给同一答案；只有在行数不齐（异常、断点续跑、
任务被跳过）或 trial 重复落盘时分开。**报告里的数字用哪把尺必须写明**。
"""
from __future__ import annotations

from math import comb
from typing import Dict, List, Optional


def _is_success(reward: float) -> bool:
    return (1 - 1e-6) <= reward <= (1 + 1e-6)


def _c_per_task(trials: Dict[int, List[float]]) -> Dict[int, int]:
    return {t: sum(1 for r in rs if _is_success(r)) for t, rs in trials.items()}


def repo_pass_hat_k_strict(rows: List[tuple]) -> Dict[int, float]:
    """严格复刻 `run.py:184-199`。`rows` 是 `(task_id, trial, reward)` 三元组，与落盘的行一一对应。

    关键差别：`num_trials = len({trial})`（去重），而 c 按 **行** 数。
    因此同一 (task, trial) 重复落盘时 c 会超过分母，比值可以 > 1 —— 这不是概率。
    这个后果是原算法自带的，不是本函数的 bug；用 `pass_hat_exceeding_one` 把它显式标出来。
    """
    rows = list(rows)
    num_trials = len({trial for _, trial, _ in rows})
    c_per: Dict[int, int] = {}
    for task_id, _trial, reward in rows:
        c_per[task_id] = c_per.get(task_id, 0) + (1 if _is_success(reward) else 0)

    out: Dict[int, float] = {}
    for k in range(1, num_trials + 1):
        s = sum(comb(c, k) / comb(num_trials, k) for c in c_per.values())
        out[k] = s / len(c_per) if c_per else 0.0
    return out


def pass_hat_exceeding_one(results: Dict[int, float]) -> List[int]:
    """哪些 k 上的 pass^k 超过 1。>1 就不是概率，报告里不能当正常数字抄。"""
    return sorted(k for k, v in results.items() if v is not None and v > 1 + 1e-9)


def repo_pass_hat_k(trials: Dict[int, List[float]]) -> Dict[int, float]:
    """旧版近似：`num_trials = max(每任务行数)`。

    ⚠️ 与 `run.py:184` 的 `len(set(trial))` 不是同一把尺。trial 编号稠密且不重复时两者相等，
    重复 trial 落盘时分叉（此时请用 `repo_pass_hat_k_strict`，它才复刻仓库行为）。
    """
    num_trials = max((len(v) for v in trials.values()), default=0)
    c_per = _c_per_task(trials)
    out: Dict[int, float] = {}
    for k in range(1, num_trials + 1):
        s = sum(comb(c, k) / comb(num_trials, k) for c in c_per.values())
        out[k] = s / len(c_per) if c_per else 0.0
    return out


def per_task_pass_hat_k(trials: Dict[int, List[float]], kmax: Optional[int] = None) -> Dict[int, Optional[float]]:
    """每任务自己的 n_i；n_i < k 记 None（不可算），均只对可算的任务取平均。"""
    if kmax is None:
        kmax = max((len(v) for v in trials.values()), default=0)
    c_per = _c_per_task(trials)
    out: Dict[int, Optional[float]] = {}
    for k in range(1, kmax + 1):
        vals = []
        for t, rs in trials.items():
            n = len(rs)
            if n < k:
                vals.append(None)
            else:
                vals.append(comb(c_per[t], k) / comb(n, k))
        scored = [v for v in vals if v is not None]
        out[k] = (sum(scored) / len(scored)) if scored else None
    return out


def computable_counts(trials: Dict[int, List[float]], kmax: Optional[int] = None) -> Dict[int, int]:
    """每个 k 上有多少个任务真正参与了平均。值必须和它一起报，否则「总体变小」不可见。"""
    if kmax is None:
        kmax = max((len(v) for v in trials.values()), default=0)
    return {k: sum(1 for rs in trials.values() if len(rs) >= k) for k in range(1, kmax + 1)}


def demo_partial_trials():
    """报告里印出的那对数字（0.75 vs 1.00）的构造。"""
    trials = {1: [1.0, 1.0, 1.0, 1.0], 2: [1.0, 1.0]}
    return repo_pass_hat_k(trials), per_task_pass_hat_k(trials)
