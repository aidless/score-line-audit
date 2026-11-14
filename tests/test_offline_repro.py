"""把 `experiments/tau_bench_offline.py` 的结论钉成断言。

这些断言依赖本机语料 `~/eval-audit-corpus/tau-bench`，没有就整体跳过 —— 但跳过要说清
是「没证据」而不是「通过」。四条断言各自的用途：

1. 我复刻的算法 == 上游 `display_metrics` 原样 exec 的结果。这一条是后面所有数字的
   地基：如果两者不等，就是我的尺错了，而不是上游错了。
2. 4 份官方轨迹里 error 行数为 0 → 已发布成绩不受「错误被折叠进分数」影响。
3. 人为注入故障后，上游的 Pass^k 确实下降 → 缺陷不是纸面推演，它能咬人。
4. README 公布的 16 格里有且只有一格超出三位小数的四舍五入范围 → 把已知偏差钉死，
   数据一换就会红，逼人重新解释。
"""
import importlib.util
import pathlib
import sys

import pytest

from scoreline.arithmetic import repo_pass_hat_k_strict

ROOT = pathlib.Path(__file__).resolve().parents[1]
CORPUS = pathlib.Path.home() / "eval-audit-corpus" / "tau-bench"
TRAJ = CORPUS / "historical_trajectories"

pytestmark = pytest.mark.skipif(
    not (TRAJ / "gpt-4o-retail.json").exists(),
    reason="语料不在本机（tau-bench historical_trajectories），这一组证据无法复算",
)

FILES = [
    "sonnet-35-new-airline.json",
    "gpt-4o-airline.json",
    "sonnet-35-new-retail.json",
    "gpt-4o-retail.json",
]


def _module():
    spec = importlib.util.spec_from_file_location(
        "tau_offline", ROOT / "experiments" / "tau_bench_offline.py"
    )
    mod = importlib.util.module_from_spec(spec)
    # 必须先登记进 sys.modules：脚本里的 @dataclass 会在执行时回查自己的模块，
    # 未登记时 dataclasses 拿到 None 直接 AttributeError。
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def offline():
    return _module()


def test_replica_matches_upstream_function_on_every_file(offline):
    """复刻与上游同值 —— 否则后面所有数字都是拿错尺量的。"""
    fn = offline.original_display_metrics(CORPUS)
    for name in FILES:
        rows = offline.load_rows(TRAJ / name)
        upstream = offline.compute_original(fn, rows)["pass_hat_k"]
        replica = repo_pass_hat_k_strict([(r.task_id, r.trial, r.reward) for r in rows])
        assert upstream == pytest.approx(replica), name


def test_official_trajectories_have_no_error_rows(offline):
    """4 份真实 run 里 error/traceback 计数为 0：这些成绩没被 A 类污染。"""
    for name in FILES:
        rows = offline.load_rows(TRAJ / name)
        assert sum(1 for r in rows if offline._is_error(r)) == 0, name


def test_injected_infra_failure_depresses_upstream_scores(offline):
    """注入「整轮 API 失败」后上游 Pass^1 下降 —— 缺陷能咬人，不是纸面推演。"""
    fn = offline.original_display_metrics(CORPUS)
    rows = offline.load_rows(TRAJ / "gpt-4o-retail.json")
    before = offline.compute_original(fn, rows)
    injected = offline._inject(rows, task_id=0, n_fail=4)
    after = offline.compute_original(fn, injected)
    assert after["pass_hat_k"][1] < before["pass_hat_k"][1]
    assert after["avg_reward"] < before["avg_reward"]


def test_simple_exclusion_raises_scores_so_it_cannot_be_the_headline(offline):
    """简剔除会把分数抬高（坏任务被一起删掉）—— 所以它只能连覆盖率一起报。"""
    fn = offline.original_display_metrics(CORPUS)
    rows = offline.load_rows(TRAJ / "gpt-4o-retail.json")
    before = offline.compute_original(fn, rows)
    injected = offline._inject(rows, task_id=0, n_fail=4)
    fixed = offline.compute_corrected(injected)
    assert fixed["pass_hat_k_per_task_denominator"][1] > before["pass_hat_k"][1]


def test_exactly_one_readme_cell_exceeds_half_ulp(offline):
    """16 格里只有 1 格超出三位小数的四舍五入范围（sonnet-35-new-airline 的 Pass^4）。

    这条不是为了「证明 README 错」，而是把已知偏差固定住：如果哪天又有第二格跑出
    范围，说明轨迹数据换了或算法改了，必须重新解释，不能默默继续引用。
    """
    fn = offline.original_display_metrics(CORPUS)
    outs = []
    for name, claimed in offline.README_LEADERBOARD.items():
        got = offline.compute_original(fn, offline.load_rows(TRAJ / name))["pass_hat_k"]
        for k, want in enumerate(claimed, start=1):
            outs.append((name, k, got[k] - want))
    bad = [(n, k) for n, k, d in outs if abs(d) > 5e-4 + 1e-9]
    assert len(outs) == 16
    assert bad == [("sonnet-35-new-airline.json", 4)], bad
