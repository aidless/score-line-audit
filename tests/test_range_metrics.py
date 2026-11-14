"""D4 判据的射程度量：把「它到底放过了多少聚合点」变成可复算的断言。

为什么需要这个文件：AUDIT-2026-11-12 §2 D4 报的是「命名启发式跳过了 40/66 个聚合点」，
这是全语料统计出来的**一次性读数**。一次性读数会腐化 —— 判据改了、语料换了，
README 里那句话没人会去重算。这里把它拆成两层：

  1) 合成用例（不依赖语料，任何机器都能跑）：逐条钉死「这种分子名 → 放过 / 保留」，
     并同时记录**已知漏报**（F1 这类指标名不在 SCORE_TOKENS 里）。
  2) 语料统计（有语料才跑）：钉死 66 / 32 两个数，且带一条反证 —— 把判据退回旧版，
     跳过数必须变成 40。这是「这条度量能红」的证明，不是装饰。

已知漏报是故意留下来的，不是 bug 待修：`SCORE_TOKENS` 只收 reward/score/acc/accuracy/
metric/result_value，所以 `f1_list`、`bleu`、`rouge` 这类指标名的平均会被放过。加词表
会同时放大假阳（`sum(lengths)/len(lengths)` 之类的普通均值），代价不对称，先记账不动。
"""
from __future__ import annotations

import ast
import pathlib
import textwrap

import pytest

from scoreline import rules

CORPUS = pathlib.Path("/home/liuzewen/eval-audit-corpus")

# 每例：(用例名, 源码, 新判据是否把它当分数聚合, 旧判据是否把它当分数聚合)
# 「新/旧」两列必须不同才有反证价值 —— 相同的那几行记录的是「放宽没影响到这里」。
D4_CASES = [
    (
        "reward_list_kept",
        """
        def f(results):
            rewards = [r.reward for r in results]
            return sum(rewards) / len(rewards)
        """,
        True,
        True,
    ),
    (
        "function_name_kept",
        """
        def average_score(vals):
            return sum(vals) / len(vals)
        """,
        True,
        False,
    ),
    (
        "assignment_target_kept",
        """
        def f(xs):
            acc = sum(v for v in xs) / len(xs)
            return acc
        """,
        True,
        False,
    ),
    (
        "generic_mean_skipped",
        """
        def mean(arr):
            return sum(arr) / len(arr)
        """,
        False,
        False,
    ),
    (
        "f1_list_known_miss",
        """
        def f(xs):
            f1_list = [x.f1 for x in xs]
            return sum(f1_list) / len(f1_list)
        """,
        False,
        False,
    ),
    (
        "label_votes_skipped",
        """
        def f(rows):
            physician_labels = [r.label for r in rows]
            return sum(physician_labels) / len(physician_labels)
        """,
        False,
        False,
    ),
]


def _admits(tree: ast.AST, node: ast.AST, core: ast.AST, parents: dict, *, legacy: bool) -> bool:
    """新判据 = 三处证据（分子名 / 函数名 / 赋值目标）；旧判据 = 只看分子名。"""
    src_names = rules._identifiers(core) - {"results", "data", "rows"}
    if legacy:
        evidence = src_names | rules._identifiers(core)
    else:
        evidence = rules._names_that_are_scores(node, core, src_names, parents)
    return rules._touches(evidence, rules.SCORE_TOKENS)


def _classify(source: str) -> tuple[bool, bool]:
    tree = ast.parse(textwrap.dedent(source))
    parents = rules._parents(tree)
    for node in ast.walk(tree):
        core = rules._average_core(node)
        if core is None:
            continue
        return (
            _admits(tree, node, core, parents, legacy=False),
            _admits(tree, node, core, parents, legacy=True),
        )
    raise AssertionError("用例里没有 sum(x)/len(x) 形态的聚合点，用例写错了")


@pytest.mark.parametrize("name,source,kept_new,kept_legacy", D4_CASES, ids=[c[0] for c in D4_CASES])
def test_d4_verdict_per_case(name: str, source: str, kept_new: bool, kept_legacy: bool) -> None:
    assert _classify(source) == (kept_new, kept_legacy), f"{name}: D4 判定与记录的口径不一致"


def test_legacy_and_new_disagree_on_at_least_two_cases() -> None:
    """反证：如果两者处处相同，说明放宽根本没起作用，上面的逐例断言就成了装饰。"""
    disagreements = [c[0] for c in D4_CASES if c[2] != c[3]]
    assert len(disagreements) >= 2, f"新旧判据只差 {disagreements}，放宽未生效"


def test_mutation_legacy_rule_turns_the_kept_cases_red(monkeypatch: pytest.MonkeyPatch) -> None:
    """反证 1：把 D4 判据退回「只看分子名」，两条 `_kept` 用例必须翻成跳过。

    这条不做的话，上面那些 `True` 断言可能只是恒真 —— 判据被悄悄改窄也没人知道。
    """
    name, source = next((c[0], c[1]) for c in D4_CASES if c[0] == "function_name_kept")
    assert _classify(source)[0] is True
    monkeypatch.setattr(
        rules,
        "_names_that_are_scores",
        lambda node, core, src_names, parents: set(src_names) | rules._identifiers(core),
    )
    assert _classify(source)[0] is False, f"{name} 在旧判据下仍被保留，反证失效"


def test_mutation_adding_f1_token_would_end_the_known_miss(monkeypatch: pytest.MonkeyPatch) -> None:
    """反证 2：给 SCORE_TOKENS 补上 `f1`，`f1_list` 就不再被放过。

    证明 f1 那条漏报确实是**词表**造成的，而不是别的原因（比如作用域、守卫）——
    否则「加词表会修好它」这个说法就没有证据。
    """
    source = next(c[1] for c in D4_CASES if c[0] == "f1_list_known_miss")
    assert _classify(source)[0] is False
    monkeypatch.setattr(rules, "SCORE_TOKENS", rules.SCORE_TOKENS + ("f1",))
    assert _classify(source)[0] is True, "补上 f1 词表后仍被放过，说明漏报另有原因"


@pytest.mark.skipif(not CORPUS.exists(), reason=f"语料不存在：{CORPUS}（只在本地跑）")
def test_corpus_skip_rate_is_pinned() -> None:
    """全语料聚合点 66 个、按 D4 跳过 32 个；旧判据跳过 40 个。

    数字变了不一定是坏事（加词表、换语料、改判据都会变），但必须有人**看见**它变了，
    所以这里钉死精确值 —— 改判据时这条会红，逼着同步改 README 与审计报告的口径。
    """
    agg = skipped_new = skipped_legacy = 0
    for path in sorted(p for p in CORPUS.rglob("*.py") if ".git" not in p.parts):
        try:
            tree = ast.parse(path.read_text(errors="ignore"))
        except SyntaxError:
            continue
        parents = rules._parents(tree)
        for node in ast.walk(tree):
            core = rules._average_core(node)
            if core is None:
                continue
            if rules._is_exclusion_guard(node, rules._value_keys(core)):
                continue
            agg += 1
            if not _admits(tree, node, core, parents, legacy=False):
                skipped_new += 1
            if not _admits(tree, node, core, parents, legacy=True):
                skipped_legacy += 1

    assert (agg, skipped_new, skipped_legacy) == (66, 32, 40)


@pytest.mark.skipif(not CORPUS.exists(), reason=f"语料不存在：{CORPUS}（只在本地跑）")
def test_known_miss_f1_is_still_missed() -> None:
    """`f1_list` 的平均被放过 —— 记录在案的真漏报。

    哪天 SCORE_TOKENS 收了 `f1`，这条会红：那时要把 README「射程」段与
    AUDIT-2026-11-12 §2 D4 的漏报清单一起改掉，而不是让文档停在旧口径上。
    """
    missed = []
    for path in sorted(CORPUS.rglob("utils.py")):
        if ".git" in path.parts or "afriqa" not in str(path):
            continue
        tree = ast.parse(path.read_text(errors="ignore"))
        parents = rules._parents(tree)
        for node in ast.walk(tree):
            core = rules._average_core(node)
            if core is None:
                continue
            if rules._is_exclusion_guard(node, rules._value_keys(core)):
                continue
            if not _admits(tree, node, core, parents, legacy=False):
                missed.append((path.as_posix(), node.lineno, sorted(rules._identifiers(core))))
    assert missed, "afriqa 的 f1 聚合不再被放过 —— 口径变了，去改文档"
    assert any("f1" in " ".join(names) for _, _, names in missed)
