"""score-line-audit 的 RED 段：先写测试，实现必须后写。

夹具就是被审代码的形状 —— tau-bench 的真实两处（run.py:89-96 / :185-186 / :185,:198）
被抽成最小可判的合成件，这样测试不依赖网络、不依赖那份仓库的现状。
"""
import textwrap

import pytest

from scoreline.rules import analyze_source, Finding

# ---------------------------------------------------------------- 夹具（坏例）

# A 类：记录里写了 error，算分只读 reward
BAD_ERROR_FOLD = '''
def display_metrics(results):
    rewards = [r.reward for r in results]
    avg_reward = sum(rewards) / len(rewards)
    return avg_reward
'''

BAD_ERROR_FOLD_WITH_FIELD = '''
def run_one(idx):
    try:
        return Result(task_id=idx, reward=float(reward))
    except Exception as e:
        return Result(task_id=idx, reward=0.0, info={"error": str(e)})

def display_metrics(results):
    rewards = [r.reward for r in results]
    avg_reward = sum(rewards) / len(rewards)
    return avg_reward
'''

# B 类：全局 max trial 当每任务分母
BAD_DENOM = '''
from math import comb

def display_metrics(results):
    num_trials = len(set([r.trial for r in results]))
    c_per_task_id = {}
    for result in results:
        c_per_task_id[result.task_id] = c_per_task_id.get(result.task_id, 0) + (1 if result.reward >= 1 else 0)
    pass_hat_ks = {}
    for k in range(1, num_trials + 1):
        s = 0
        for c in c_per_task_id.values():
            s += comb(c, k) / comb(num_trials, k)
        pass_hat_ks[k] = s / len(c_per_task_id)
    return pass_hat_ks
'''

# ---------------------------------------------------------------- 夹具（好例）

GOOD_BOTH = '''
from math import comb

def run_one(idx):
    try:
        return Result(task_id=idx, reward=float(reward))
    except Exception as e:
        return Result(task_id=idx, reward=None, info={"error": str(e)})

def display_metrics(results):
    ok = [r for r in results if r.info.get("error") is None and r.reward is not None]
    rewards = [r.reward for r in ok]
    avg_reward = sum(rewards) / len(rewards)

    trials_per_task = {}
    for r in ok:
        trials_per_task.setdefault(r.task_id, []).append(r.reward)

    pass_hat_ks = {}
    for k in range(1, 5):
        vals = []
        for rewards_i in trials_per_task.values():
            n = len(rewards_i)
            c = sum(1 for x in rewards_i if x >= 1 - 1e-6)
            vals.append(comb(c, k) / comb(n, k) if n >= k else None)
        scored = [v for v in vals if v is not None]
        pass_hat_ks[k] = sum(scored) / len(scored) if scored else None
    return {"avg_reward": avg_reward, "pass_hat_ks": pass_hat_ks}
'''


def findings_of(src: str, path: str = "fixture.py"):
    return analyze_source(textwrap.dedent(src), path)


# ---------------------------------------------------------------- A 类断言

def test_error_field_recorded_but_score_line_ignores_it_is_flagged():
    """RED：错误字段存在 + 算分行不读它 -> 必须报 ERROR_FOLDED_INTO_SCORE。"""
    fs = findings_of(BAD_ERROR_FOLD_WITH_FIELD)
    rules = {f.rule for f in fs}
    assert "ERROR_FOLDED_INTO_SCORE" in rules, fs


def test_error_fold_finding_carries_line_and_evidence():
    """缺陷必须带 path:line 与证据行（AGENTS.md 第 25 条：无引用即丢弃）。"""
    fs = [f for f in findings_of(BAD_ERROR_FOLD_WITH_FIELD, "run.py")
          if f.rule == "ERROR_FOLDED_INTO_SCORE"]
    assert len(fs) == 1
    f = fs[0]
    assert f.path == "run.py"
    assert f.line > 0
    assert any("error_field_recorded_at_line" in e for e in f.evidence), f.evidence
    assert any("aggregation:" in e for e in f.evidence), f.evidence


def test_no_error_field_means_rule_a_is_silent():
    """GREEN 的反面：库里根本没记 error 字段 -> A 类不适用，不许硬报。"""
    fs = findings_of(BAD_ERROR_FOLD)
    assert not [f for f in fs if f.rule == "ERROR_FOLDED_INTO_SCORE"]


def test_error_aware_aggregation_is_not_flagged():
    """GREEN：聚合先过滤 error 再算分 -> 不报。"""
    fs = findings_of(GOOD_BOTH)
    assert not [f for f in fs if f.rule == "ERROR_FOLDED_INTO_SCORE"], fs


# ---------------------------------------------------------------- B 类断言

def test_global_max_trial_denominator_is_flagged():
    """RED：`num_trials = len(set(trial))` 当每任务分母 -> 必须报 DENOMINATOR_DRIFT。"""
    fs = findings_of(BAD_DENOM)
    rules = {f.rule for f in fs}
    assert "DENOMINATOR_DRIFT" in rules, fs


def test_denominator_finding_points_at_the_loop_not_the_definition():
    """证据必须指向真正出错的那一行（comb 比值所在循环），不是变量定义行。"""
    fs = [f for f in findings_of(BAD_DENOM, "run.py") if f.rule == "DENOMINATOR_DRIFT"]
    assert len(fs) == 1
    f = fs[0]
    src = textwrap.dedent(BAD_DENOM).splitlines()
    assert "for k in range" in src[f.line - 1], f"suspect line {f.line}: {src[f.line - 1]!r}"
    assert any("global_denominator_defined_at" in e for e in f.evidence), f.evidence


def test_per_task_denominator_is_not_flagged():
    """GREEN：每任务用自己的 n_i，且 n_i<k 记为不可算 -> 不报。"""
    fs = findings_of(GOOD_BOTH)
    assert not [f for f in fs if f.rule == "DENOMINATOR_DRIFT"], fs


# ---------------------------------------------------------------- 反向变异

def test_good_fixture_yields_zero_findings():
    """整份合规夹具必须零发现（防「乱杀」）。"""
    assert findings_of(GOOD_BOTH) == []


def test_rule_a_and_b_are_independent():
    """同一份坏代码同时犯两条，必须各报一次，不许合并成一条。"""
    bad = BAD_ERROR_FOLD_WITH_FIELD.replace(
        "    avg_reward = sum(rewards) / len(rewards)\n    return avg_reward",
        textwrap.dedent(BAD_DENOM).split("def display_metrics")[1].split("return pass_hat_ks")[0]
        .join(["    avg_reward = sum(rewards) / len(rewards)\n", "\n    return pass_hat_ks"]),
    )
    # 上面拼装脆弱，改用显式组合更稳
    bad = BAD_ERROR_FOLD_WITH_FIELD + "\n" + BAD_DENOM.split("from math import comb", 1)[1]
    fs = findings_of(bad)
    rules = sorted(f.rule for f in fs)
    assert rules.count("ERROR_FOLDED_INTO_SCORE") >= 1
    assert rules.count("DENOMINATOR_DRIFT") >= 1


# ---------------------------------------------------------------- C 类夹具

# C 类：API 失败时把「错误文案」当模型输出返回，下游照常判错
BAD_ERROR_TEXT = '''
def __call__(self, message_list):
    while True:
        try:
            response = self.client.chat.completions.create(model=self.model)
            return SamplerResponse(response_text=response.choices[0].message.content)
        except BadRequestError as e:
            return SamplerResponse(response_text="No response (bad request).")
'''

GOOD_ERROR_TEXT = '''
def __call__(self, message_list):
    while True:
        try:
            response = self.client.chat.completions.create(model=self.model)
            return SamplerResponse(response_text=response.choices[0].message.content)
        except BadRequestError as e:
            return SamplerResponse(response_text=None, error={"type": "BadRequestError", "detail": str(e)})
'''


def test_error_text_returned_as_model_output_is_flagged():
    """RED：except 块里返回一段错误文案当 response_text -> 必须报 ERROR_TEXT_AS_OUTPUT。"""
    fs = findings_of(BAD_ERROR_TEXT)
    assert any(f.rule == "ERROR_TEXT_AS_OUTPUT" for f in fs), fs


def test_error_text_finding_anchors_at_the_return_in_except():
    fs = [f for f in findings_of(BAD_ERROR_TEXT, "sampler.py") if f.rule == "ERROR_TEXT_AS_OUTPUT"]
    assert len(fs) == 1, fs
    f = fs[0]
    src = textwrap.dedent(BAD_ERROR_TEXT).splitlines()
    assert "No response" in src[f.line - 1], f"line {f.line}: {src[f.line - 1]!r}"
    assert f.path == "sampler.py"


def test_error_flag_in_record_is_not_flagged():
    """GREEN：错误文案不写进 response_text，而是单列 error 字段 -> 不报。"""
    fs = findings_of(GOOD_ERROR_TEXT)
    assert not [f for f in fs if f.rule == "ERROR_TEXT_AS_OUTPUT"], fs


# ------------------------------------------------- C 类的第二种形态：赋值

BAD_ERROR_EMPTY_ASSIGN = '''
def run_one(sampler, prompt):
    try:
        resp = sampler(prompt)
        response_text = resp.response_text
    except Exception as e:
        response_text = ""
    extracted = parse_answer(response_text)
    score = score_mgsm(correct, extracted)
    return score
'''

GOOD_ERROR_EMPTY_ASSIGN = '''
def run_one(sampler, prompt):
    try:
        resp = sampler(prompt)
        response_text = resp.response_text
    except Exception as e:
        response_text = ""
        errored = True
        error_detail = str(e)
    extracted = parse_answer(response_text)
    if errored:
        return None
    return score_mgsm(correct, extracted)
'''


def test_error_swallowed_into_empty_output_is_flagged():
    """RED：except 里 `response_text = ""` 再照常打分 -> 必须报 ERROR_TEXT_AS_OUTPUT。"""
    fs = findings_of(BAD_ERROR_EMPTY_ASSIGN)
    assert any(f.rule == "ERROR_TEXT_AS_OUTPUT" for f in fs), fs


def test_empty_assignment_finding_anchors_at_the_assignment():
    fs = [f for f in findings_of(BAD_ERROR_EMPTY_ASSIGN, "mgsm.py") if f.rule == "ERROR_TEXT_AS_OUTPUT"]
    assert len(fs) == 1, fs
    f = fs[0]
    src = textwrap.dedent(BAD_ERROR_EMPTY_ASSIGN).splitlines()
    assert 'response_text = ""' in src[f.line - 1], f"line {f.line}: {src[f.line - 1]!r}"


def test_empty_assignment_with_error_flag_is_not_flagged():
    """GREEN：except 里同时留了错误标记 -> 下游能区分，不报。"""
    fs = findings_of(GOOD_ERROR_EMPTY_ASSIGN)
    assert not [f for f in fs if f.rule == "ERROR_TEXT_AS_OUTPUT"], fs


# ------------------------------------------- C 类的假阳性（真代码抓出来的）

BAD_INGESTION_NOT_SCORING = '''
def ingest_directory_contents(root_dir, include_tests=False):
    files_content = {}
    for relative_path in list_files(root_dir, include_tests=include_tests):
        filename = os.path.join(root_dir, relative_path)
        encoding = detect_encoding(filename)
        if encoding is None:
            content = "[BINARY DATA FILE]"
        else:
            try:
                with open(filename, encoding=encoding) as file:
                    content = file.read()
            except (UnicodeDecodeError, LookupError):
                content = "[BINARY DATA FILE]"
        files_content[relative_path] = content
    return files_content
'''


def test_placeholder_in_file_ingestion_is_not_scoring_defect():
    """GREEN：占位文案写进的是「读到的文件内容」，不是模型输出 -> 不许报。

    这条是被真代码抓出来的假阳性：SWE-bench
    swebench/inference/make_datasets/utils.py:289 的 `content = "[BINARY DATA FILE]"`
    与评分毫无关系。
    """
    fs = findings_of(BAD_INGESTION_NOT_SCORING)
    assert not [f for f in fs if f.rule == "ERROR_TEXT_AS_OUTPUT"], fs
