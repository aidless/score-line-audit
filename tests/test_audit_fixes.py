"""AUDIT-2026-11-12 报告 §4 的修法对应的 RED 测试（先写测试，实现后写）。

每条都对应报告里的一个编号，注释写明「改之前为什么会红」：
  D1  守卫跨函数借证据 —— 同一文件里有一个合规函数，就会给另一个函数的裸聚合作保。
  D2  等价过滤写法只认推导式 —— append/continue 三种惯用法被误判成缺陷。
  D3  解析失败的文件被静默丢弃 —— 仍计入分母、仍报「干净」。
  D4  分子名必须含分数词 —— 函数名/赋值目标已经说明是分数，却不认。
  D5  复刻用 max(行数) 当分母，而 run.py 用 len(set(trial)) —— 重复 trial 时分叉，
      原算法能算出 pass^k > 1（不可能的概率）。
"""
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from scoreline.rules import analyze_source
from scoreline import arithmetic

ROOT = Path(__file__).resolve().parents[1]

ERROR_RECORD = '''
def run_one(idx):
    try:
        return Result(task_id=idx, reward=float(reward))
    except Exception as e:
        return Result(task_id=idx, reward=0.0, info={"error": str(e)})
'''


def rules_hit(src):
    return [f.rule for f in analyze_source(textwrap.dedent(src), "fixture.py")]


# ------------------------------------------------------------------ D1

def test_d1_guard_does_not_leak_across_functions():
    """RED（改之前）：合规兄弟函数借用同名变量，把 bad 的缺陷挡掉了 -> 0 findings。"""
    src = ERROR_RECORD + '''
def bad(results):
    rewards = [r.reward for r in results]
    return sum(rewards) / len(rewards)

def good(results):
    rewards = [r.reward for r in results if r.info.get("error") is None]
    return sum(rewards) / len(rewards)
'''
    assert "ERROR_FOLDED_INTO_SCORE" in rules_hit(src)


def test_d1_control_same_code_without_the_good_sibling_is_flagged():
    """GREEN 对照：同一段 bad 单独存在时必须报（证明上一条的差异来自兄弟函数）。"""
    src = ERROR_RECORD + '''
def bad(results):
    rewards = [r.reward for r in results]
    return sum(rewards) / len(rewards)
'''
    assert "ERROR_FOLDED_INTO_SCORE" in rules_hit(src)


# ------------------------------------------------------------------ D2

D2_HEAD = ERROR_RECORD + '''
def display(results):
'''

D2_IDIOMS = {
    "comprehension_filter": '''
    rewards = [r.reward for r in results if r.info.get("error") is None]
    return sum(rewards) / len(rewards)
''',
    "copy_then_sum": '''
    keep = [r.reward for r in results if r.info.get("error") is None]
    return sum(keep) / len(keep)
''',
    "append_when_none": '''
    rewards = []
    for r in results:
        if r.info.get("error") is None:
            rewards.append(r.reward)
    return sum(rewards) / len(rewards)
''',
    "append_after_continue": '''
    rewards = []
    for r in results:
        if r.info.get("error"):
            continue
        rewards.append(r.reward)
    return sum(rewards) / len(rewards)
''',
    "append_when_info_present": '''
    rewards = []
    for r in results:
        if not r.info:
            continue
        rewards.append(r.reward)
    return sum(rewards) / len(rewards)
''',
}


@pytest.mark.parametrize("name", sorted(D2_IDIOMS))
def test_d2_equivalent_filters_are_all_silent(name):
    """RED（改之前）：append/continue 三种写法都被误报成 ERROR_FOLDED_INTO_SCORE。"""
    src = D2_HEAD + D2_IDIOMS[name]
    assert "ERROR_FOLDED_INTO_SCORE" not in rules_hit(src), name


def test_d2_control_unfiltered_append_is_still_flagged():
    """反向守卫：把过滤条件删掉，同样的 append 形态必须报——
    否则「不报」只是因为我放宽到不认识缺陷了。"""
    src = D2_HEAD + '''
    rewards = []
    for r in results:
        rewards.append(r.reward)
    return sum(rewards) / len(rewards)
'''
    assert "ERROR_FOLDED_INTO_SCORE" in rules_hit(src)


def test_d2_control_filter_on_unrelated_field_is_still_flagged():
    """反向守卫 2：过滤条件与错误无关（按 temperature 筛）不算守卫。"""
    src = D2_HEAD + '''
    rewards = []
    for r in results:
        if r.temperature is not None:
            rewards.append(r.reward)
    return sum(rewards) / len(rewards)
'''
    assert "ERROR_FOLDED_INTO_SCORE" in rules_hit(src)


# ------------------------------------------------------------------ D4

def test_d4_score_aggregation_named_by_result_and_function_is_flagged():
    """RED（改之前）：分子叫 `labels`、但函数叫 `compute_score`、结果赋给 `accuracy`
    —— 三处都在说这是分数聚合，命名启发式却整段跳过。"""
    src = ERROR_RECORD + '''
def compute_score(results):
    labels = [r.reward for r in results]
    accuracy = sum(labels) / len(labels)
    return accuracy
'''
    assert "ERROR_FOLDED_INTO_SCORE" in rules_hit(src)


def test_d4_control_unrelated_average_stays_silent():
    """反向守卫：既不叫分数、函数也不叫分数、结果也不叫分数的聚合不许报。"""
    src = ERROR_RECORD + '''
def summarize(results):
    lengths = [r.n_turns for r in results]
    mean_len = sum(lengths) / len(lengths)
    return mean_len
'''
    assert "ERROR_FOLDED_INTO_SCORE" not in rules_hit(src)


# ------------------------------------------------------------------ D3

def _run_cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "scoreline", *args],
        cwd=ROOT, capture_output=True, text=True,
    )


def _bad_and_good(tmp_path):
    (tmp_path / "bad.py").write_text("def f(:\n", encoding="utf-8")
    (tmp_path / "ok.py").write_text("print('fine')\n", encoding="utf-8")
    return tmp_path


def test_d3_parse_failure_is_not_reported_as_clean(tmp_path):
    """RED（改之前）：1 个坏文件 + 1 个好文件 -> exit=0 且打印 NO_FINDINGS。"""
    d = _bad_and_good(tmp_path)
    r = _run_cli("scan", str(d))
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "NO_FINDINGS" not in r.stdout, r.stdout


def test_d3_json_separates_targets_from_parsed(tmp_path):
    """RED（改之前）：JSON 里 `scanned` 是目标路径数，看不出哪个文件没被分析。"""
    d = _bad_and_good(tmp_path)
    r = _run_cli("scan", "--json", str(d))
    payload = json.loads(r.stdout)
    assert len(payload["targets"]) == 2, payload
    assert len(payload["parsed"]) == 1, payload
    assert [Path(p).name for p in payload["unparsed"]] == ["bad.py"], payload


def test_d3_clean_directory_still_exits_zero(tmp_path):
    """GREEN：全是好文件时不许因为新增的解析统计而变成非零。"""
    (tmp_path / "ok.py").write_text("print('fine')\n", encoding="utf-8")
    r = _run_cli("scan", str(tmp_path))
    assert r.returncode == 0, (r.stdout, r.stderr)


# ------------------------------------------------------------------ D5

# run.py 的输入是「行」：每行一个 (task_id, trial, reward)。重复 trial 是可达的
# （run.py:59-61 直接用 config.task_ids 不去重，types.py:84 是用户可传的 List[int]）。
ROWS_DUPLICATE_TRIAL = [
    (7, 0, 1.0),
    (7, 0, 1.0),
    (7, 1, 1.0),
    (7, 1, 1.0),
]


def test_d5_strict_replication_reproduces_impossible_probability():
    """RED（改之前）：没有严格复刻，也没有 pass^k>1 的读数。

    run.py:184 的 num_trials = len(set(trial)) = 2，而 reward 行数是 4，
    c = 4 > num_trials -> comb(4,1)/comb(2,1) = 2.0。概率 > 1 是原算法的真后果。
    """
    got = arithmetic.repo_pass_hat_k_strict(ROWS_DUPLICATE_TRIAL)
    assert round(got[1], 6) == 2.0, got
    assert round(got[2], 6) == 6.0, got


def test_d5_strict_and_rowcount_agree_when_trials_are_dense():
    """GREEN：trial 编号稠密且不重复时，两把尺必须给同一答案——
    否则我改的不是「复刻」，而是换了一把尺。"""
    rows = [(1, 0, 1.0), (1, 1, 1.0), (1, 2, 0.0), (1, 3, 1.0),
            (2, 0, 1.0), (2, 1, 0.0), (2, 2, 1.0), (2, 3, 1.0)]
    strict = arithmetic.repo_pass_hat_k_strict(rows)
    legacy = arithmetic.repo_pass_hat_k({1: [1.0, 1.0, 0.0, 1.0], 2: [1.0, 0.0, 1.0, 1.0]})
    for k in legacy:
        assert strict[k] == pytest.approx(legacy[k]), (k, strict, legacy)


def test_d5_over_one_is_detectable_not_silently_printed():
    """读数必须自带「>1 就不是概率」的判决，否则报告里会当正常数字抄。"""
    got = arithmetic.repo_pass_hat_k_strict(ROWS_DUPLICATE_TRIAL)
    bad = arithmetic.pass_hat_exceeding_one(got)
    assert bad == [1, 2], bad
    clean = arithmetic.repo_pass_hat_k_strict([(1, 0, 1.0), (1, 1, 0.0)])
    assert arithmetic.pass_hat_exceeding_one(clean) == []
