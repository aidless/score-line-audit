"""分母漂移的算术后果，可独立复算。

两把尺：
  repo_pass_hat_k      复刻 tau-bench `run.py:184-199` 的算法——全局 max trial 当每任务分母。
  per_task_pass_hat_k  每任务用自己的 n_i；n_i < k 时记 None（「不可算」），不折成 0。

两把尺在「所有任务都跑满」时给同一答案；只有在行数不齐（异常、断点续跑、任务被跳过）时分开。
"""
from __future__ import annotations

from math import comb
from typing import Dict, List, Optional


def _c_per_task(trials: Dict[int, List[float]]) -> Dict[int, int]:
    return {t: sum(1 for r in rs if (1 - 1e-6) <= r <= (1 + 1e-6)) for t, rs in trials.items()}


def repo_pass_hat_k(trials: Dict[int, List[float]]) -> Dict[int, float]:
    """复刻仓库算法：`num_trials = len(set(trial))`，所有任务共用这个分母。"""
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
