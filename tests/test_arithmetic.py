"""分母漂移的算术后果：必须能独立复算，且数字可被外部核。

测试不调用外部的 tau-bench 仓库，只复刻它的算法（run.py:188-199），
这样报告里印出的 0.75 / 1.00 这一对照可以被任何人用本文件重跑。
"""
import pytest
from scoreline.arithmetic import computable_counts, repo_pass_hat_k, per_task_pass_hat_k

TRIALS_PARTIAL = {1: [1.0, 1.0, 1.0, 1.0], 2: [1.0, 1.0]}
TRIALS_FULL = {1: [1.0, 1.0, 1.0, 1.0], 2: [1.0, 1.0, 1.0, 1.0]}


def test_partial_trials_change_pass_1_under_repo_algorithm():
    """RED：task2 只有 2 行时，仓库算法把 pass^1 从 1.00 压到 0.75。"""
    got = repo_pass_hat_k(TRIALS_PARTIAL)
    assert round(got[1], 4) == 0.75, got


def test_full_trials_agree_between_both_algorithms():
    """GREEN 的核心：跑满时两把尺一致 -> 缺陷只在「行数不齐」时咬人。"""
    for k in (1, 2, 3, 4):
        assert repo_pass_hat_k(TRIALS_FULL)[k] == pytest.approx(per_task_pass_hat_k(TRIALS_FULL)[k]), k


def test_correct_algorithm_keeps_pass_1_at_one():
    got = per_task_pass_hat_k(TRIALS_PARTIAL)
    assert round(got[1], 4) == 1.0, got


def test_k_beyond_per_task_trials_shrinks_population_and_must_be_declared():
    """k 超过某任务次数时：不可算的任务被剔除，**总体变小**——值不是 0，但一定要同时报 n。

    我第一版断言写的是 `got[4] is None`，跑出来是 1.0。是我把语义写错了：
    正确做法是「只在可算任务上平均」，但那等于换了总体，所以必须把 n_computable
    一并输出，否则 1.0 会被误读成「四个任务都稳」。
    """
    vals = per_task_pass_hat_k(TRIALS_PARTIAL, kmax=4)
    n = computable_counts(TRIALS_PARTIAL, kmax=4)
    assert round(vals[4], 4) == 1.0
    assert n[4] == 1 and n[1] == 2, (n, "总体从 2 个任务缩到 1 个，必须可见")


def test_repo_algorithm_collapses_k_beyond_trials_to_zero_ish():
    """仓库算法在 k=4 时把只有 2 次试验的任务贡献接近 0，把「不确定」说成「失败」。"""
    got = repo_pass_hat_k(TRIALS_PARTIAL)
    assert got[4] == 0.5, got  # task1=1 分、task2=0 分，平均 0.5


def test_demo_returns_the_pair_used_in_the_report():
    from scoreline.arithmetic import demo_partial_trials
    a, b = demo_partial_trials()
    assert round(a[1], 4) == 0.75 and round(b[1], 4) == 1.0
