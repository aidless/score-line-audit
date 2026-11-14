"""把 `experiments/tau_bench_offline.py` 的结论钉成断言。

数据来源是仓库内的 `tests/fixtures/trajectories.json`（26 KB，由
`experiments/make_trajectories_fixture.py` 从官方 `historical_trajectories/` 压缩而来，
只保留 `(task_id, trial, reward, 是否带 error)`），所以**这些断言在 CI 上无网络也能真跑**。
原始 4 份文件共 50 MB，vendored 不现实；fixture 与原始文件的一致性由
`test_vendored_fixture_matches_corpus` 在本机有语料时比对 sha256 + 逐行守住。

五条断言各自的用途：

1. `test_official_trajectories_have_no_error_rows` —— 4 份真实 run 的 error 行为 0，
   所以「错误被折叠进分数」在这几次 run 上没有实际后果（「没触发」≠「不会触发」）。
2. `test_injected_infra_failure_depresses_upstream_scores` —— 人为注入故障后上游 Pass^1
   确实下降：缺陷能咬人，不是纸面推演。
3. `test_simple_exclusion_raises_scores_so_it_cannot_be_the_headline` —— 简单剔除会**抬分**
   （坏任务被一起删掉），所以它只能连覆盖率一起报，不能当修正方案。
4. `test_exactly_one_readme_cell_exceeds_half_ulp` —— 16 格里恰好一格超出三位小数的
   四舍五入范围；数据或算法一变就会红，逼人重新解释。
5. `test_replica_matches_upstream_function_on_every_file` —— 复刻 == 上游 `display_metrics`
   原样 exec 的结果。这条必须有上游源码，语料不在本机时 skip（并说明是「没证据」）。
"""
import hashlib
import importlib.util
import json
import pathlib
import sys
from statistics import mean

import pytest

from scoreline.arithmetic import repo_pass_hat_k_strict

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "trajectories.json"
CORPUS = pathlib.Path.home() / "eval-audit-corpus" / "tau-bench"
TRAJ = CORPUS / "historical_trajectories"

FILES = [
    "sonnet-35-new-airline.json",
    "gpt-4o-airline.json",
    "sonnet-35-new-retail.json",
    "gpt-4o-retail.json",
]

needs_corpus = pytest.mark.skipif(
    not (TRAJ / "gpt-4o-retail.json").exists(),
    reason="本机没有 tau-bench 语料，这条证据无法复算（skip 不等于通过）",
)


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


@pytest.fixture(scope="module")
def data(offline):
    payload = json.loads(FIXTURE.read_text())
    out = {}
    for name in FILES:
        out[name] = [
            offline.Row(task_id=t, trial=tr, reward=rw,
                        info={"error": "x", "traceback": "..."} if err else {})
            for t, tr, rw, err in payload[name]["rows"]
        ]
    return out


def _upstream(rows, offline):
    """上游 `display_metrics` 的等价算法：全行平均 + `len(set(trial))` 分母。

    与真函数等值这一条由 `test_replica_matches_upstream_function_on_every_file` 守。
    """
    return {
        "avg_reward": mean(r.reward for r in rows),
        "pass_hat_k": repo_pass_hat_k_strict([(r.task_id, r.trial, r.reward) for r in rows]),
    }


def test_official_trajectories_have_no_error_rows(data, offline):
    """4 份真实 run 里 error/traceback 行数为 0：这些成绩没被 A 类污染。"""
    for name in FILES:
        assert sum(1 for r in data[name] if offline._is_error(r)) == 0, name


def test_injected_infra_failure_depresses_upstream_scores(data, offline):
    """注入「整轮 API 失败」后上游 Pass^1 下降 —— 缺陷能咬人，不是纸面推演。"""
    rows = data["gpt-4o-retail.json"]
    before = _upstream(rows, offline)
    injected = offline._inject(rows, task_id=0, n_fail=4)
    after = _upstream(injected, offline)
    assert after["pass_hat_k"][1] < before["pass_hat_k"][1]
    assert after["avg_reward"] < before["avg_reward"]


def test_simple_exclusion_raises_scores_so_it_cannot_be_the_headline(data, offline):
    """简剔除会把分数抬高（坏任务被一起删掉）—— 所以它只能连覆盖率一起报。"""
    rows = data["gpt-4o-retail.json"]
    before = _upstream(rows, offline)
    injected = offline._inject(rows, task_id=0, n_fail=4)
    fixed = offline.compute_corrected(injected)
    assert fixed["pass_hat_k_per_task_denominator"][1] > before["pass_hat_k"][1]


def test_exactly_one_readme_cell_exceeds_half_ulp(data, offline):
    """16 格里只有 1 格超出三位小数的四舍五入范围（sonnet-35-new-airline 的 Pass^4）。

    这条不是为了「证明 README 错」，而是把已知偏差固定住：如果哪天又有第二格跑出
    范围，说明轨迹数据换了或算法改了，必须重新解释，不能默默继续引用。
    """
    outs = []
    for name, claimed in offline.README_LEADERBOARD.items():
        got = _upstream(data[name], offline)["pass_hat_k"]
        for k, want in enumerate(claimed, start=1):
            outs.append((name, k, got[k] - want))
    bad = [(n, k) for n, k, d in outs if abs(d) > 5e-4 + 1e-9]
    assert len(outs) == 16
    assert bad == [("sonnet-35-new-airline.json", 4)], bad


@needs_corpus
def test_vendored_fixture_matches_corpus(data, offline):
    """fixture 不是凭空造的：sha256 与逐行内容都要对得上原始语料。"""
    payload = json.loads(FIXTURE.read_text())
    for name in FILES:
        path = TRAJ / name
        assert payload[name]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest(), name
        original = offline.load_rows(path)
        assert len(original) == len(data[name]), name
        for got, want in zip(data[name], original):
            assert (got.task_id, got.trial, got.reward) == (want.task_id, want.trial, want.reward), name
            assert offline._is_error(got) == offline._is_error(want), name


@needs_corpus
def test_replica_matches_upstream_function_on_every_file(offline):
    """复刻与上游同值 —— 否则前面所有数字都是拿错尺量的。"""
    fn = offline.original_display_metrics(CORPUS)
    for name in FILES:
        rows = offline.load_rows(TRAJ / name)
        upstream = offline.compute_original(fn, rows)["pass_hat_k"]
        replica = repo_pass_hat_k_strict([(r.task_id, r.trial, r.reward) for r in rows])
        assert upstream == pytest.approx(replica), name
