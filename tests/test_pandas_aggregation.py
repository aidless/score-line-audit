"""规则 D：DataFrame / Series 聚合里的错误折叠。

为什么单独一条规则而不并进 A：A 的判据形状是 `sum(x) / len(x)`，消息文案说的是
「错误行被算进分子分母」。pandas 的形态是 `df[...].mean()`，分子分母由库隐藏，
两者的证据链不同，混在一条规则里文案会骗人。

为什么要有这条：tau2-bench（现代主流 harness）全用 pandas 聚合。工具对它的
`NO_FINDINGS` 无法区分「干净」与「射程外」——那个 0 不是证据。这条规则让
「射程外」变成「能判」。

假阳是本规则的主要风险：lm-evaluation-harness 的 toksuite 有大量
`robustness_df.mean(axis=1)`、`df['age'].std()` 这类统计矩阵，它们不是分数聚合。
每条「应沉默」用例都是照着语料里真实存在的形态写的。
"""
from __future__ import annotations

import textwrap

import pytest

from scoreline import rules
from scoreline.rules import analyze_source

RULE = "DATAFRAME_ERROR_FOLDED"

# 每例：(名字, 源码, 是否应报, 为什么)
CASES = [
    (
        "series_mean_no_filter",
        """
        import pandas as pd
        def report(results):
            df = pd.DataFrame(results)
            df["error"] = [r.info.get("error") for r in results]
            return df["reward"].mean()
        """,
        True,
        "错误行直接进了 mean 的分母",
    ),
    (
        "groupby_mean_no_filter",
        """
        import pandas as pd
        def report(results):
            df = pd.DataFrame(results)
            df["error"] = [r.info.get("error") for r in results]
            return df.groupby("task_id")["reward"].mean()
        """,
        True,
        "按任务分组的均值同样把错误行算成 0 分",
    ),
    (
        "np_mean_lambda",
        """
        import numpy as np
        def report(results):
            errors = [r.info.get("error") for r in results]
            return np.mean([r.reward for r in results])
        """,
        True,
        "numpy 形态与 sum/len 等价，A 规则扫不到",
    ),
    (
        "boolean_mask_filter",
        """
        import pandas as pd
        def report(results):
            df = pd.DataFrame(results)
            df["error"] = [r.info.get("error") for r in results]
            ok = df[df["error"].isna()]
            return ok["reward"].mean()
        """,
        False,
        "布尔索引已经排除错误行",
    ),
    (
        "query_filter",
        """
        import pandas as pd
        def report(results):
            df = pd.DataFrame(results)
            df["error"] = [r.info.get("error") for r in results]
            return df.query("error.isna()")["reward"].mean()
        """,
        False,
        ".query 已排除错误行",
    ),
    (
        "dropna_filter",
        """
        import pandas as pd
        def report(results):
            df = pd.DataFrame(results)
            df["error"] = [r.info.get("error") for r in results]
            return df.dropna(subset=["reward"])["reward"].mean()
        """,
        False,
        ".dropna 已排除缺失（很多 harness 用 NaN 表示错误）",
    ),
    (
        "robustness_matrix_no_score_name",
        """
        import pandas as pd
        def report(robustness_df, results):
            robustness_df["error"] = [r.info.get("error") for r in results]
            return robustness_df.drop(columns=["model_name"]).mean(axis=1)
        """,
        False,
        "语料真实形态：稳健性矩阵，不是分数聚合，名字里没有分数词",
    ),
    (
        "no_error_channel_at_all",
        """
        import pandas as pd
        def report(df):
            return df["reward"].mean()
        """,
        False,
        "整个文件没有 error 通道，规则 D 不适用",
    ),
    (
        "filter_in_same_function_only",
        """
        import pandas as pd
        def report(results):
            df = pd.DataFrame(results)
            df["error"] = [r.info.get("error") for r in results]
            return df["reward"].mean()
        def other(results):
            df = pd.DataFrame(results)
            df["error"] = [r.info.get("error") for r in results]
            return df[df["error"].isna()]["reward"].mean()
        """,
        True,
        "另一个函数里的过滤不能借给 report（同 A 类守卫的作用域纪律）",
    ),
]


@pytest.mark.parametrize("name,source,should_flag,why", CASES, ids=[c[0] for c in CASES])
def test_rule_d_verdict(name: str, source: str, should_flag: bool, why: str) -> None:
    findings = [f for f in analyze_source(textwrap.dedent(source), "fixture.py") if f.rule == RULE]
    assert bool(findings) is should_flag, f"{name}: {why}；实际 {[(f.line, f.message) for f in findings]}"


def test_every_case_is_honoured_not_just_most() -> None:
    """非空性与覆盖面：应报的 ≥3、应沉默的 ≥4，防止有人把用例删到只剩两边各一条。"""
    flag = sum(1 for c in CASES if c[2])
    quiet = sum(1 for c in CASES if not c[2])
    assert flag >= 3 and quiet >= 4, (flag, quiet)


def test_mutation_without_name_gate_flags_the_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    """反证：拆掉名字判据，`robustness_df.mean(axis=1)` 必须被误报。

    这条证明「名字判据」真的在挡假阳，而不是摆设 —— 否则上面那条沉默断言
    可能只是因为规则根本没匹配到那个节点。
    """
    source = next(c[1] for c in CASES if c[0] == "robustness_matrix_no_score_name")
    assert not [f for f in analyze_source(textwrap.dedent(source), "fixture.py") if f.rule == RULE]
    monkeypatch.setattr(rules, "_touches", lambda names, tokens: True)
    assert [f for f in analyze_source(textwrap.dedent(source), "fixture.py") if f.rule == RULE], (
        "拆掉名字判据后仍未命中，说明那条沉默断言测的不是名字判据"
    )


def test_mutation_without_guard_lookup_flags_the_filtered_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """反证：拆掉「找排除痕迹」这一步，过滤过的写法必须被误报。"""
    source = next(c[1] for c in CASES if c[0] == "boolean_mask_filter")
    assert not [f for f in analyze_source(textwrap.dedent(source), "fixture.py") if f.rule == RULE]
    monkeypatch.setattr(rules, "_has_exclusion_chain", lambda node, parents: False)
    assert [f for f in analyze_source(textwrap.dedent(source), "fixture.py") if f.rule == RULE], (
        "拆掉排除链检测后仍未命中，说明那条沉默断言是假的"
    )


def test_evidence_names_the_error_branch() -> None:
    """强证据必须落在 evidence 里：只报「没有过滤」是不够的。

    这条锁住的是判据的**可核查性** —— 读报告的人要能直接跳到
    `except:` 里那行 `scores = [np.NAN]`，而不是自己去猜错误从哪进的。
    """
    source = """
        import numpy as np
        def aggregate(results):
            try:
                scores = [model.score(r) for r in results]
            except Exception as e:
                print(e)
                scores = [np.NAN]
            return {"bleurt": np.mean(scores)}
    """
    findings = [f for f in analyze_source(textwrap.dedent(source), "f.py") if f.rule == RULE]
    assert len(findings) == 1
    assert any("error_branch_feeds_input_at_line(s): 8" == e for e in findings[0].evidence), (
        findings[0].evidence
    )


# ---- tau2-bench 上撞出来的两类「证据不足」，沉默比报警更诚实 ----------------


def _findings(src):
    return analyze_source(textwrap.dedent(src))

CROSS_FUNCTION_FILTER = """
import pandas as pd

def prepare(results):
    df = pd.DataFrame(results)
    return df, len(df)

def metrics(results):
    try:
        df, n = prepare(results)
    except Exception as exc:
        print(exc)
    error_count = int(df["error"].notna().sum()) if "error" in df.columns else 0
    return df.reward.mean(), error_count
"""

CONDITIONAL_APPEND = """
from statistics import mean

def summarize(trials):
    errors = [t for t in trials if t.status == "error"]
    scores = []
    for trial in trials:
        if trial.status == "scored":
            scores.append(trial.reward)
    return mean(scores), len(errors)
"""


def test_filter_in_the_caller_counts_as_insufficient_evidence():
    """`df, n = prepare(results)`：过滤在 `prepare` 里，静态看不到。

    tau2-bench `src/tau2/metrics/agent_metrics.py:239` 就是这一形态 ——
    过滤发生在同文件 `get_metrics_df` 的 `:145`，但聚合在另一个函数。
    规则 D 只认同一函数内的排除痕迹，所以这类必须沉默，不能报。
    """
    assert _findings(CROSS_FUNCTION_FILTER) == []


def test_mutation_treating_callee_return_as_raw_data_turns_it_red(monkeypatch):
    """反证：把 `prepare` 当成构造函数（假装它不处理数据），假阳必须回来。"""
    from scoreline import rules as R

    monkeypatch.setattr(R, "_CONSTRUCTORS", R._CONSTRUCTORS + ("prepare",))
    found = _findings(CROSS_FUNCTION_FILTER)
    assert any(f.rule == "DATAFRAME_ERROR_FOLDED" for f in found), [
        (f.rule, f.line) for f in found
    ]


def test_append_inside_an_if_counts_as_insufficient_evidence():
    """`if trial.status == "scored": scores.append(...)` —— 条件在筛，但字面不含 error。

    tau2-bench `src/tau2/metrics/benchmark.py:510` 是这一形态。静态判不出
    `status == "scored"` 算不算「排除错误样本」，按纪律沉默。
    """
    assert _findings(CONDITIONAL_APPEND) == []


def test_mutation_ignoring_the_if_guard_turns_it_red(monkeypatch):
    """反证：让 `_inside_if` 恒为假（假装没看见那个 if），假阳必须回来。"""
    from scoreline import rules as R

    monkeypatch.setattr(R, "_inside_if", lambda node, parents: False)
    found = _findings(CONDITIONAL_APPEND)
    assert any(f.rule == "DATAFRAME_ERROR_FOLDED" for f in found), [
        (f.rule, f.line) for f in found
    ]
