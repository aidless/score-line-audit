"""score-line-audit 检测规则（实现）。

只打三类缺陷，三类都必须能给出 `path:line` 与一段可复现的合成算例：

  A. ERROR_FOLDED_INTO_SCORE
     结果记录里同时存在「错误标记」与「数值分」两个字段，但算分那一行只读数值分，
     从不读错误标记 -> 错误（API 失败 / 超时 / traceback）被静默算成「模型做错了」。

  B. DENOMINATOR_DRIFT
     多层试验（每任务跑 k 次）的聚合用「全局最大 trial 数」当分母，而不是每个任务
     自己的试验次数 -> 当某个任务的行数少于全局 max（异常、续跑、跳过）时，
     pass^k 会被系统性压低，且 k 超过该任务次数时直接当作 0 而不是「不可算」。

  C. ERROR_TEXT_AS_OUTPUT
     `except` 块里把一段「人话错误文案」当模型的 response_text 返回，而不是把错误单列到
     一个字段 -> 下游把这段文案当作模型答错的输出，与真的答错不可区分。

三条都是语法层可判的：都不依赖跑起来，只看聚合/错误处理代码怎么搬数据。

设计要点（前两条是被自己的测试逼出来的，第三条是被 AUDIT-2026-11-12 逼出来的）：
  1) A 类**不能只看聚合那一行**。合规写法通常是「先过滤成新变量，再对过滤后的列表求平均」
     ——过滤在上一行，聚合在这一行，只看这一行会把合规代码判成缺陷。所以必须顺着
     分子变量往前一步，看它的定义处有没有引用错误标记。
  2) B 类**必须按比值去重**。同一段 comb 比值会被外层 `for k` 和内层 `for c` 同时包含，
     逐层上报会把一处缺陷报成两条。报的应当是比值所在的最内层循环。
  3) A 类的守卫查找**必须绑定在同一个函数作用域内**（`_has_error_guard(src, scope, ...)`）。
     曾经在整棵树里按变量名找定义：同一文件里只要有一个合规函数也叫 `rewards`，
     另一个函数的裸聚合就会被它借来的守卫挡住（假阴性）。同名分数变量在真实仓库里
     很常见，这不是理论风险。
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Set

ERROR_TOKENS = ("error", "exception", "traceback", "failed_reason", "is_error", "timeout")
# 分数名 token。匹配方式是子串（`t in name.lower()`），所以短的通用缩写不能收：
# `em` 会命中 item / problem / system，`wer` 会命中 answer —— 这两个裸词刻意不收，
# 要写就写 `em_score` / `wer_score`（那样靠 `score` 就够了）。
# `tests/test_score_tokens.py` 两个方向都钉住了：该认的要认，该沉默的要沉默。
SCORE_TOKENS = (
    "reward",
    "score",
    "acc",
    "accuracy",
    "metric",
    "result_value",
    "f1",
    "bleu",
    "rouge",
    "exact_match",
)

# 规则清单与对外元数据：顺序即 SARIF 里 rules[] 的顺序（ruleIndex 就是它的下标）。
# level 是我自己的判断，不是业界规定：A 类直接把基础设施故障算成模型答错、
# 会改变已发布数字，取 error；B/C 类同样是错的但影响面更窄，取 warning。
RULE_IDS = (
    "ERROR_FOLDED_INTO_SCORE",
    "DENOMINATOR_DRIFT",
    "ERROR_TEXT_AS_OUTPUT",
    "DATAFRAME_ERROR_FOLDED",
)

RULE_META = {
    "ERROR_FOLDED_INTO_SCORE": {
        "name": "ErrorFoldedIntoScore",
        "level": "error",
        "shortDescription": "记录里有错误标记，但算分只读数值分，错误被算成答错",
    },
    "DENOMINATOR_DRIFT": {
        "name": "DenominatorDrift",
        "level": "warning",
        "shortDescription": "用全局最大 trial 数当每任务分母，行数不全时 pass^k 被系统性压低",
    },
    "ERROR_TEXT_AS_OUTPUT": {
        "name": "ErrorTextAsOutput",
        "level": "warning",
        "shortDescription": "except 里把错误文案当模型输出返回，与真的答错不可区分",
    },
    "DATAFRAME_ERROR_FOLDED": {
        "name": "DataframeErrorFolded",
        "level": "error",
        "shortDescription": (
            "DataFrame/Series 聚合前没有排除错误样本：异常分支塞入的占位值会被当成一个正常样本计入均值"
        ),
    },
}


@dataclass
class Finding:
    rule: str
    path: str
    line: int
    message: str
    evidence: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "rule": self.rule,
            "path": self.path,
            "line": self.line,
            "message": self.message,
            "evidence": self.evidence,
        }


# ------------------------------------------------------------------ AST 小工具

def _names_in(node: ast.AST) -> Set[str]:
    """收集子树里出现过的所有标识符（含属性名、下标键的字符串常量）。"""
    out: Set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            out.add(n.value)
    return out


def _touches(names: Iterable[str], tokens: Iterable[str]) -> bool:
    for name in names:
        low = name.lower()
        for t in tokens:
            if t in low:
                return True
    return False


def _fmt(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # pragma: no cover
        return ast.dump(node)[:80]


def _call_name(call: ast.Call) -> Optional[str]:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return None


def _parents(tree: ast.AST) -> dict:
    """子节点 -> 父节点映射（用于「向上找最近的循环」）。"""
    return {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}


# --------------------------------------------------------------------- A 类

def _error_dict_sites(tree: ast.AST) -> List[ast.Dict]:
    """文件里把错误信息记进记录的地方（`{"error": ..., "traceback": ...}` 之类）。"""
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Dict):
            continue
        keys = [k.value for k in n.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
        if any(k.lower() in ERROR_TOKENS or k.lower().startswith(ERROR_TOKENS) for k in keys):
            out.append(n)
    return out


def _definitions_of(name: str, scope: ast.AST) -> List[ast.AST]:
    """**在给定作用域内**该名字的所有定义（赋值、for 目标、推导式、函数参数）。

    `scope` 必须是「聚合所在的那个函数」（或模块顶层），不能整棵树——
    否则 A 函数的合规写法会给 B 函数的裸聚合作保（AUDIT-2026-11-12 §2 D1）。
    """
    defs: List[ast.AST] = []
    for n in ast.walk(scope):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    defs.append(n.value)
        elif isinstance(n, (ast.AnnAssign,)):
            if isinstance(n.target, ast.Name) and n.target.id == name and n.value is not None:
                defs.append(n.value)
        elif isinstance(n, (ast.For, ast.AsyncFor)):
            if isinstance(n.target, ast.Name) and n.target.id == name:
                defs.append(n.iter)
        elif isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            for gen in n.generators:
                if isinstance(gen.target, ast.Name) and gen.target.id == name:
                    defs.append(n)
    return defs


def _average_core(node: ast.AST) -> Optional[ast.AST]:
    """`sum(x) / len(x)` 里的 `x`（或 `sum(x)/len(y)`，取分子实参）。"""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = node.left
        if isinstance(left, ast.Call) and _call_name(left) in ("sum", "mean", "average", "fsum"):
            if left.args:
                return left.args[0]
    return None


def _identifiers(node: ast.AST) -> Set[str]:
    """只取 Name/属性（不用字符串常量，避免把 dict 键误当变量）。"""
    out: Set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
    return out


def _atoms(node: ast.AST) -> Set[str]:
    """Name/属性 + 字符串常量。守卫检测用这个：`r.info.get("error")` 的错误标记
    恰恰是写在字符串键里的，只用 _identifiers 会漏掉合规写法（实测踩过）。"""
    out = _identifiers(node)
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            out.add(n.value)
    return out


def _compares_to_none(node: ast.AST) -> bool:
    """子树里有没有和 None 作比较（`v is not None` 这类「不可算就剔除」的守卫）。"""
    for n in ast.walk(node):
        if isinstance(n, ast.Compare):
            for operand in [n.left] + list(n.comparators):
                if isinstance(operand, ast.Constant) and operand.value is None:
                    return True
    return False


def _value_keys(node: ast.AST) -> Set[str]:
    """表达式「在说哪个字段」的键：优先属性名，没有属性才退回变量名。

    只比变量名会把 `r.temperature is not None` 与 `r.reward` 判成同一个东西——
    两者共有的 `r` 只是循环变量，与被平均的量无关。
    """
    attrs = {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
    if attrs:
        return attrs
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _none_compared_keys(node: ast.AST) -> Set[str]:
    """`x is None` / `x is not None` 里那个 x 在说哪些字段。"""
    out: Set[str] = set()
    for n in ast.walk(node):
        if not isinstance(n, ast.Compare):
            continue
        operands = [n.left] + list(n.comparators)
        if not any(isinstance(o, ast.Constant) and o.value is None for o in operands):
            continue
        for o in operands:
            if isinstance(o, ast.Constant) and o.value is None:
                continue
            out |= _value_keys(o)
    return out


# 记录里装错误信息的容器字段名。`if not r.info:` 是最常见的等价过滤写法之一，
# 报出来就是假阳性（AUDIT-2026-11-12 §2 D2）。
_ERROR_CONTAINER_FIELDS = ("info",)


def _is_exclusion_guard(node: ast.AST, averaged_keys: Iterable[str] = (),
                        lenient_none: bool = False) -> bool:
    """这个条件是不是「把不该进的条目剔掉」的守卫。三种都算：

      ① 按错误标记剔：error / exception / traceback / is_error / timeout / info 容器；
      ② 对被平均的那个值做 None 检查（`r.reward is not None`）——排除不可算的值；
      ③ 与 None 比较但对象**不是**被平均的值（`r.temperature is not None`）**不算**：
         它剔的是缺 temperature 的记录，错误记录照样被折进平均，那是真缺陷。
    """
    atoms = _atoms(node)
    if _touches(atoms, ERROR_TOKENS):
        return True
    if any(f in atoms for f in _ERROR_CONTAINER_FIELDS):
        return True
    if _compares_to_none(node):
        if lenient_none:
            return True  # 推导式的 if 子句：它筛的就是被收集的那批元素
        return bool(_none_compared_keys(node) & set(averaged_keys))
    return False


_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)


def _has_error_guard(names: Set[str], scope: ast.AST, depth: int = 3,
                     averaged_keys: Iterable[str] = ()):
    """从这些名字往上追定义（**只在 scope 内**），看链上是否出现过错误标记。"""
    frontier = set(names)
    seen: Set[str] = set()
    for _ in range(depth):
        nxt: Set[str] = set()
        for name in frontier:
            if name in seen:
                continue
            seen.add(name)
            for d in _definitions_of(name, scope):
                if _is_exclusion_guard(d, averaged_keys,
                                       lenient_none=isinstance(d, _COMPREHENSIONS)):
                    return True, getattr(d, "lineno", 0)
                nxt |= _identifiers(d)
        frontier = nxt - seen
        if not frontier:
            break
    return False, None


def _within(node: ast.AST, stmts: List[ast.stmt]) -> bool:
    """node 是否出现在这些语句里（按对象身份，不按行号）。"""
    return any(node is x for s in stmts for x in ast.walk(s))


def _append_guarded(name: str, scope: ast.AST, averaged_keys: Iterable[str] = ()):
    """变量用 `accumulate = []` + `append` 累积时，append 有没有被错误守卫条件性保护。

    三种等价写法都要认（否则是真假阳性，AUDIT-2026-11-12 §2 D2）：
        if <guard>: v.append(...)              # 保留分支
        if <guard>: continue; v.append(...)     # 排除分支
        if <guard>: pass else: v.append(...)    # 保留在 else
    """
    for loop in [n for n in ast.walk(scope) if isinstance(n, (ast.For, ast.AsyncFor, ast.While))]:
        appends = [
            n for n in ast.walk(loop)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "append"
            and isinstance(n.func.value, ast.Name) and n.func.value.id == name
        ]
        if not appends:
            continue
        # 被 append 进去的那个值在说哪些字段——None 守卫要跟它比，不是跟循环变量比。
        appended_keys: Set[str] = set(averaged_keys)
        for a in appends:
            for arg in a.args:
                appended_keys |= _value_keys(arg)
        for n in ast.walk(loop):
            if not isinstance(n, ast.If) or not _is_exclusion_guard(n.test, appended_keys):
                continue
            # 形态 A：append 落在 if 的任一分支里 -> 条件性累积
            if any(_within(a, n.body) or _within(a, n.orelse) for a in appends):
                return True, getattr(n, "lineno", 0)
            # 形态 B：`if <guard>: continue`，且 append 在它之后
            if any(isinstance(s, ast.Continue) for s in n.body):
                guard_line = getattr(n, "lineno", 0)
                if any(getattr(a, "lineno", 0) > guard_line for a in appends):
                    return True, guard_line
    return False, None


def _assignment_targets(node: ast.AST, parents: dict) -> Set[str]:
    """如果 node 是某条赋值的右值，返回赋值目标名（小写）。"""
    parent = parents.get(node)
    if parent is None:
        return set()
    names, value = _assignment(parent)
    if names and value is node:
        return set(names)
    return set()


def _names_that_are_scores(node: ast.AST, core: ast.AST, src_names: Set[str], parents: dict) -> Set[str]:
    """「这是分数聚合」的三处独立证据：分子名、所在函数名、结果赋给的名字。

    只认分子名会漏掉 60% 的聚合点（AUDIT-2026-11-12 §2 D4）；但也不是「越宽越好」——
    三处都不像分数就继续沉默，否则会把 `sum(lengths)/len(lengths)` 这类普通均值报成缺陷。
    """
    evidence = set(src_names) | _identifiers(core)
    fn = _enclosing_function(node, parents)
    if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        evidence.add(fn.name)
    evidence |= _assignment_targets(node, parents)
    return evidence


def rule_a_error_folded(tree: ast.AST, path: str) -> List[Finding]:
    findings: List[Finding] = []
    error_sites = _error_dict_sites(tree)
    if not error_sites:
        return findings  # 库里根本没记录错误 -> 不适用本条
    error_lines = sorted({getattr(e, "lineno", 0) for e in error_sites})
    parents = _parents(tree)

    for node in ast.walk(tree):
        core = _average_core(node)
        if core is None:
            continue
        averaged_keys = _value_keys(core)

        # ① 聚合行自己就看了错误 -> 合规
        if _is_exclusion_guard(node, averaged_keys):
            continue

        # ② 分子的来源变量：顺着定义往前一步
        src_names = _identifiers(core) - {"results", "data", "rows"}
        if not _touches(_names_that_are_scores(node, core, src_names, parents), SCORE_TOKENS):
            continue  # 三处证据里没有一处说明它是分数聚合

        # ③ 只在这个聚合 **所在的函数** 里追定义链（最多 3 跳）：跨函数借守卫会漏报，
        #    而库里同名分数变量很常见（`rewards`/`scores` 到处都是）。
        scope = _enclosing_function(node, parents) or tree
        guarded, guard_line = _has_error_guard(src_names, scope, depth=3,
                                               averaged_keys=averaged_keys)
        if not guarded:
            # ④ append 累积形态：`v = []` + `if <guard>: v.append(...)`。
            #    定义链只能看到 `= []`，看不到累积时做过的筛除。
            guarded, guard_line = _append_guarded(next(iter(src_names), ""), scope,
                                                  averaged_keys) if len(src_names) == 1 else (False, None)
        if guarded:
            continue

        findings.append(
            Finding(
                rule="ERROR_FOLDED_INTO_SCORE",
                path=path,
                line=getattr(node, "lineno", 1),
                message=(
                    "算分表达式只读数值分，分子来源里没有任何错误标记过滤；"
                    "记录中明明存在 error 字段，API 失败/超时会被静默计成「模型答错」。"
                ),
                evidence=[
                    f"aggregation: {_fmt(node)} (line {getattr(node, 'lineno', 1)})",
                    "error_field_recorded_at_line(s): " + ", ".join(str(x) for x in error_lines[:5]),
                    "score_source_names: " + ", ".join(sorted(src_names)),
                    "scope: " + (getattr(scope, "name", "<module>")),
                    "upstream_guard: none found"
                    + (f" (checked {guard_line})" if guard_line else ""),
                ],
            )
        )
    return findings


# --------------------------------------------------------------------- B 类

def _global_denominator(tree: ast.AST) -> Optional[dict]:
    """找 `num_trials = len(set([...]))` 这类全局试验数定义。"""
    names: Set[str] = set()
    lines: Set[int] = set()
    for n in ast.walk(tree):
        if not isinstance(n, ast.Assign):
            continue
        if len(n.targets) != 1 or not isinstance(n.targets[0], ast.Name):
            continue
        value = n.value
        if not isinstance(value, ast.Call) or _call_name(value) != "len" or not value.args:
            continue
        inner = value.args[0]
        if isinstance(inner, ast.Call) and _call_name(inner) == "set":
            names.add(n.targets[0].id)
            lines.add(getattr(n, "lineno", 0))
    if not names:
        return None
    return {"names": names, "lines": lines}


def _comb_ratios(node: ast.AST) -> List[ast.AST]:
    """`comb(c, k) / comb(n, k)` 形态的比值。"""
    out = []
    for n in ast.walk(node):
        if not isinstance(n, ast.BinOp) or not isinstance(n.op, ast.Div):
            continue
        left, right = n.left, n.right
        if isinstance(left, ast.Call) and _call_name(left) == "comb" and \
           isinstance(right, ast.Call) and _call_name(right) == "comb":
            out.append(n)
    return out


def _ancestor_loops(node: ast.AST, parents: dict) -> List[ast.AST]:
    out = []
    cur = node
    while cur in parents:
        cur = parents[cur]
        if isinstance(cur, (ast.For, ast.AsyncFor, ast.While)):
            out.append(cur)
    return out


def _binds_global_denominator(loop: ast.AST, denom_names: Set[str]) -> bool:
    """这层循环是不是把「全局分母」绑成了自己的范围（`for k in range(1, num_trials+1)`）。"""
    for field_name in ("iter", "test"):
        node = getattr(loop, field_name, None)
        if node is not None and (_identifiers(node) & denom_names):
            return True
    return False


def rule_b_denominator_drift(tree: ast.AST, path: str) -> List[Finding]:
    findings: List[Finding] = []
    denom_ctx = _global_denominator(tree)
    if not denom_ctx:
        return findings

    parents = _parents(tree)
    for ratio in _comb_ratios(tree):
        denom_names = _identifiers(ratio.right)
        if not (denom_names & denom_ctx["names"]):
            continue
        loops = _ancestor_loops(ratio, parents)
        culprit = next((l for l in loops if _binds_global_denominator(l, denom_ctx["names"])), None)
        if culprit is None:
            culprit = loops[0] if loops else ratio
        line = getattr(culprit, "lineno", 1)
        findings.append(
            Finding(
                rule="DENOMINATOR_DRIFT",
                path=path,
                line=line,
                message=(
                    "pass^k 的分母用全局最大 trial 数；某任务实际试验次数更少时"
                    "（异常、断点续跑、任务被跳过）该任务被系统性压低，k 超过其次数时计 0。"
                ),
                evidence=[
                    "global_denominator_defined_at: "
                    + ", ".join(str(x) for x in sorted(denom_ctx["lines"])),
                    f"ratio_site: {_fmt(ratio)} (line {getattr(ratio, 'lineno', 1)})",
                    f"culprit_loop: {getattr(culprit, 'lineno', 1)}",
                    "denominator_names: " + ", ".join(sorted(denom_names & denom_ctx["names"])),
                ],
            )
        )
    return findings


# --------------------------------------------------------------------- C 类

_RESPONSE_FIELDS = ("response_text", "output", "prediction", "completion")
# 刻意不含 "content" / "answer" / "text"：它们同时是「读到的文件内容」「标准答案」的常用名，
# 含进去会把 SWE-bench 那种 `content = "[BINARY DATA FILE]"` 的文件读取判成评分缺陷
# （真代码实测假阳性，已固化为 tests/test_rules.py 的 GREEN 断言）。

# 只有当一个函数里出现「评分/解码」这类调用时，才认为它在做评测。
_SCORING_TOKENS = ("score", "evaluate", "grade", "reward", "metric", "accuracy", "parse_answer", "extract_answer")


def _assignment(node: ast.AST):
    """把赋值节点归一成 (目标名列表, 值表达式)；不是赋值就返回 (None, None)。"""
    if isinstance(node, ast.Assign):
        names = []
        for t in node.targets:
            if isinstance(t, ast.Name):
                names.append(t.id.lower())
            elif isinstance(t, ast.Attribute):
                names.append(t.attr.lower())
            elif isinstance(t, ast.Subscript):
                names.append(_fmt(t).lower())
            elif isinstance(t, (ast.Tuple, ast.List)):
                # `df, n = prepare_dfs(results)`：解包后的每个名字都指向同一个来源，
                # 不展开就查不到它的赋值语句，规则 D 会以为「没有过滤」。
                for e in t.elts:
                    if isinstance(e, ast.Name):
                        names.append(e.id.lower())
        return names, node.value
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        names = []
        if isinstance(node.target, ast.Name):
            names.append(node.target.id.lower())
        elif isinstance(node.target, ast.Attribute):
            names.append(node.target.attr.lower())
        return names, node.value
    return None, None


def _enclosing_function(node: ast.AST, parents: dict) -> Optional[ast.AST]:
    cur = node
    while cur in parents:
        cur = parents[cur]
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return cur
    return None


def _looks_like_scoring(fn: Optional[ast.AST]) -> bool:
    if fn is None:
        return False
    return _touches(_atoms(fn), _SCORING_TOKENS)


def rule_c_error_text_as_output(tree: ast.AST, path: str) -> List[Finding]:
    """C: except 分支把错误文案塞进「模型输出」字段，且该函数确实在评分/解码。"""
    findings: List[Finding] = []
    parents = _parents(tree)

    handlers: List[ast.ExceptHandler] = [n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler)]
    if not handlers:
        return findings

    for h in handlers:
        # 这个 except 块有没有把「错误」本身留下来？（变量名或字符串键里带 error/exception…）
        # 注意：必须排除 handler 自身的类型名——`except Exception as e:` 里的 Exception
        # 是「捕获什么」，不是「留下什么」。不排除会把每个 except 块都判成已留痕（实测踩过）。
        own_type_names = _atoms(h.type) if h.type is not None else set()
        body_names = set()
        for stmt in h.body:
            body_names |= _atoms(stmt)
        handler_keeps_error = _touches(body_names - own_type_names, ERROR_TOKENS)

        # 形态一：except 里给「模型输出」变量赋了个空串/占位文案，下游照常打分。
        # 这是弱信号（裸变量名），必须加场景约束：函数本身得在评分/解码。
        scoring_ctx = _looks_like_scoring(_enclosing_function(h, parents))
        if not handler_keeps_error and scoring_ctx:
            for node in ast.walk(h):
                targets, value = _assignment(node)
                if targets is None:
                    continue
                for tname in targets:
                    if tname not in _RESPONSE_FIELDS:
                        continue
                    if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
                        continue
                    findings.append(
                        Finding(
                            rule="ERROR_TEXT_AS_OUTPUT",
                            path=path,
                            line=getattr(node, "lineno", 1),
                            message=(
                                "except 分支把错误吞成空输出/占位文案，下游照样解码并打分；"
                                "这条记录与「模型真的答错」不可区分，基础设施故障被计成能力不足。"
                            ),
                            evidence=[
                                f"handler: except {_fmt(h.type) if h.type else 'Exception'} (line {getattr(h, 'lineno', 1)})",
                                f"assigns_placeholder_to_output: {tname} = {value.value!r} (line {getattr(node, 'lineno', 1)})",
                                "handler_keeps_error_flag: False",
                            ],
                        )
                    )

        # 形态二：except 里 return 一个带「模型输出」字段的对象。
        # 这是强信号（字段名是 response_text/output/prediction/completion），不需要 scoring gate：
        # 只要把错误文案塞进这些字段，无论哪一层打分都会把它当模型输出。
        for node in ast.walk(h):
            if not isinstance(node, ast.Return) or node.value is None:
                continue
            call = node.value
            if not isinstance(call, ast.Call):
                continue
            # 先看这个 return 有没有同时带上错误字段（带上了就合规）
            carried_fields = set()
            for kw in call.keywords:
                if kw.arg:
                    carried_fields.add(kw.arg.lower())
            if any(t in f for f in carried_fields for t in ERROR_TOKENS):
                continue

            for kw in call.keywords:
                if not kw.arg or kw.arg.lower() not in _RESPONSE_FIELDS:
                    continue
                val = kw.value
                if not isinstance(val, ast.Constant) or not isinstance(val.value, str):
                    continue
                if not val.value.strip():
                    continue
                findings.append(
                    Finding(
                        rule="ERROR_TEXT_AS_OUTPUT",
                        path=path,
                        line=getattr(node, "lineno", 1),
                        message=(
                            "except 分支把一段错误文案当作模型输出返回；下游无法把这条记录与"
                            "「模型真的答错」区分开，分数因此把基础设施故障计成能力不足。"
                        ),
                        evidence=[
                            f"handler: except {_fmt(h.type) if h.type else 'Exception'} (line {getattr(h, 'lineno', 1)})",
                            f"returns_error_text_as: {kw.arg} = {val.value!r} (line {getattr(node, 'lineno', 1)})",
                            f"other_return_fields: {sorted(carried_fields - {kw.arg.lower()})}",
                        ],
                    )
                )
    return findings


# --------------------------------------------------------------------- 入口

# --------------------------------------------------------------- rule D

# 聚合方法：只收「把一组值压成一个数」的，且必须能表达「平均值」语义。
# 刻意不收 `.sum()`：`df['num_samples'].sum()` 是计数（toksuite 真有这一行），
# 收进来会立刻多出一条假阳，而 sum 形态的分数聚合已由 A 规则覆盖。
_AGG_METHODS = ("mean", "median")
_AGG_FUNCS = ("mean", "nanmean")
_REDUCER_MODULES = ("np", "numpy", "statistics", "st")
# 排除痕迹：这些调用一旦出现在聚合的接收者链上，说明作者已经处理过脏行。
_EXCLUSION_ATTRS = ("query", "dropna", "notna", "isna", "drop_duplicates")
_ERROR_WORDS = ("error", "exception", "traceback", "infra")
# 这些调用是「从原始数据构造」，能不能看到过滤由它们自己的实参决定；
# 其他函数调用的返回值一律视为「可能已在别处处理过」——证据不足就沉默。
_CONSTRUCTORS = (
    "DataFrame",
    "Series",
    "read_csv",
    "read_json",
    "read_parquet",
    "list",
    "dict",
    "array",
    "np.array",
)


def _has_error_channel(tree: ast.AST) -> bool:
    """文件里是否存在某种「错误」的表达。

    没有 error 通道的文件，错误不可能被折叠进分数 —— 规则 D 整段不适用。
    这是防假阳的第一道闸：lm-eval 的 toksuite 里 `df.mean(axis=1)` 密集出现，
    但它们所在文件里根本没有 error 概念。
    """
    if _error_dict_sites(tree):
        return True
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            low = node.value.lower()
            if any(w in low for w in _ERROR_WORDS):
                return True
    return False


def _is_agg_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    fn = node.func
    if isinstance(fn, ast.Attribute):
        if fn.attr in _AGG_METHODS:
            return True
        if fn.attr in ("agg", "aggregate") and node.args:
            first = node.args[0]
            return (
                isinstance(first, ast.Constant)
                and isinstance(first.value, str)
                and "mean" in first.value
            )
        return False
    if isinstance(fn, ast.Name) and fn.id in _AGG_FUNCS:
        return True
    if isinstance(fn, ast.Attribute) and fn.attr in _AGG_FUNCS:
        return isinstance(fn.value, ast.Name) and fn.value.id in _REDUCER_MODULES
    return False


def _agg_receiver(node: ast.Call) -> Optional[ast.AST]:
    """聚合作用在谁身上：`df.mean()` 取 `df`，`np.mean(x)` 取 `x`。

    区别很重要：`np.mean` 的 `fn.value` 是模块名 `np`，把它当接收者会
    让名字判据永远看不到 `reward`，numpy 形态就永远漏报。
    """
    fn = node.func
    if isinstance(fn, ast.Attribute):
        base = fn.value
        if isinstance(base, ast.Name) and base.id in _REDUCER_MODULES and node.args:
            return node.args[0]
        if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
            if base.value.id in _REDUCER_MODULES and node.args:
                return node.args[0]
        return base
    return node.args[0] if node.args else None


def _mentions_exclusion(expr: ast.AST) -> bool:
    for node in ast.walk(expr):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in _EXCLUSION_ATTRS:
                return True
            # `.drop(...)` 常用来删列（`drop(columns=[...])`），只有实参里
            # 出现 error 字样时才算排除错误行。
            if attr == "drop" and any(
                isinstance(a, ast.Constant) and isinstance(a.value, str)
                and any(w in a.value.lower() for w in _ERROR_WORDS)
                for a in node.args
            ):
                return True
        # 布尔索引 df[mask] / df[df.error.isna()]：下标不是常量就是过滤
        if isinstance(node, ast.Subscript) and not isinstance(node.slice, ast.Constant):
            return True
        # `[x.score for x in xs if x.error is None]`：推导式里的错误条件
        if isinstance(node, ast.comprehension) and node.ifs:
            for cond in node.ifs:
                if _is_error_condition(cond):
                    return True
    return False


def _is_error_condition(cond: ast.AST) -> bool:
    """一个布尔条件是不是在筛错误样本。"""
    for node in ast.walk(cond):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if any(w in node.value.lower() for w in _ERROR_WORDS):
                return True
        if isinstance(node, ast.Attribute) and node.attr.lower() in (
            "error",
            "errors",
            "is_error",
            "exception",
        ):
            return True
    return _compares_to_none(cond)


def _has_exclusion_chain(node: ast.Call, parents: dict) -> bool:
    """聚合的接收者链上，本函数内有没有排除错误行的痕迹。

    只看同一个函数作用域（`_enclosing_function`）—— 别的函数过滤过，
    不代表这次聚合过滤了。这条纪律与 A 规则的 `_definitions_of` 同源。
    """
    recv = _agg_receiver(node)
    if recv is None:
        return False
    scope = _enclosing_function(node, parents) or node
    seen: Set[str] = set()

    def walk_expr(expr: ast.AST, depth: int) -> bool:
        if expr is None or depth <= 0:
            return False
        if _mentions_exclusion(expr):
            return True
        if _built_by_conditional_append(expr, scope, parents):
            return True
        # 接收者常是 `ok["reward"]` 这种下标：过滤写在 `ok` 的赋值上，
        # 所以要顺着表达式里出现的每个 Name 追它的来源，不能只看顶层是不是 Name。
        for sub in ast.walk(expr):
            if not isinstance(sub, ast.Name) or sub.id in seen:
                continue
            seen.add(sub.id)
            for stmt in ast.walk(scope):
                if not isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                    continue
                names, value = _assignment(stmt)
                if not names or sub.id.lower() not in names:
                    continue
                if walk_expr(value, depth - 1):
                    return True
                # 数据是别的函数算好传进来的（`df, n = prepare_dfs(results)`）：
                # 过滤可能发生在那个函数里，静态看不到 —— 证据不足，沉默。
                if isinstance(value, ast.Call) and _call_name(value) not in _CONSTRUCTORS:
                    if not _mentions_exclusion(value):
                        return True
                if isinstance(value, ast.Tuple):
                    if any(
                        isinstance(e, ast.Call) and _call_name(e) not in _CONSTRUCTORS
                        for e in value.elts
                    ):
                        return True
        return False

    return walk_expr(recv, 4)


def _agg_names(expr: ast.AST) -> Set[str]:
    """接收者身上能当证据的名字：变量/属性 + 字符串下标（列名）。"""
    names = set(_identifiers(expr))
    for node in ast.walk(expr):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value)
    return names




def _inside_if(node: ast.AST, parents: Dict[ast.AST, ast.AST]) -> bool:
    cur = parents.get(node)
    while cur is not None:
        if isinstance(cur, (ast.If, ast.IfExp)):
            return True
        cur = parents.get(cur)
    return False


def _built_by_conditional_append(expr: ast.AST, scope: ast.AST, parents: dict) -> bool:
    """接收者是不是在某个 `if` 里被 `append` 出来的。

    `if trial.status == TrialStatus.SCORED: task_rewards[k].append(trial.reward)`
    已经滤掉了未评分的 trial，但条件里的枚举名不含 error 字样，规则 D 看不见。
    这类属于**证据不足**：无法静态判断那个条件是不是在筛错误，按纪律沉默。
    """
    names = {n.id for n in ast.walk(expr) if isinstance(n, ast.Name)}
    for node in ast.walk(scope):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "append"
        ):
            continue
        base = node.func.value
        if isinstance(base, ast.Name) and base.id in names and _inside_if(node, parents):
            return True
    return False


def _except_fed_lines(expr: ast.AST, scope: ast.AST) -> List[int]:
    """聚合输入在哪些 except 分支里被赋过值。

    这是比「没有过滤」更硬的证据：错误路径显式往聚合输入里塞占位值
    （`[np.NAN]`、`0`、空列表），说明作者知道会出错，却让错误变成了一个样本。
    """
    names = {n.id for n in ast.walk(expr) if isinstance(n, ast.Name)}
    lines: List[int] = []
    for handler in ast.walk(scope):
        if not isinstance(handler, ast.ExceptHandler):
            continue
        for stmt in ast.walk(handler):
            if not isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                continue
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            if any(isinstance(t, ast.Name) and t.id in names for t in targets):
                lines.append(stmt.lineno)
    return sorted(set(lines))


def _scope_has_error_words(scope: ast.AST) -> bool:
    """同一函数作用域里有没有 error 字样（列名/字典键/日志文案）。

    为什么按作用域而不是按文件：文件级的「有线」判据会把纯数学工具函数
    （`lm_eval/api/metrics.py` 的 `exact_match`）也拉进射程，它同文件的别处
    有 except，于是 `np.mean(score_list)` 被误报成错误折叠。
    """
    for node in ast.walk(scope):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if any(w in node.value.lower() for w in _ERROR_WORDS):
                return True
    return False

def rule_d_dataframe_error_folded(tree: ast.AST, path: str) -> List[Finding]:
    """规则 D：DataFrame/Series 聚合前没有排除错误行。

    与 A 的区别（决定了为什么它是独立规则而不是 A 的扩展）：A 的证据链是
    `sum(x) / len(y)` 两个显式节点；D 的分子分母藏在库内部，唯一可见的证据是
    「接收者链上有没有过滤」和「被聚合的东西名字像不像分数」。
    """
    parents = _parents(tree)
    findings: List[Finding] = []
    for node in ast.walk(tree):
        if not _is_agg_call(node):
            continue
        recv = _agg_receiver(node)
        if recv is None:
            continue
        if not _touches(_agg_names(recv), SCORE_TOKENS):
            continue
        if _has_exclusion_chain(node, parents):
            continue
        scope = _enclosing_function(node, parents) or tree
        except_lines = _except_fed_lines(recv, scope)
        # 两条独立证据，任一成立才报：
        #   强 —— 异常分支真的在给聚合输入赋值（`except: scores = [np.NAN]`）；
        #   弱 —— 同一函数里出现了 error 字样，说明这份数据本来就带错误字段。
        # 都没有就不适用：纯数学工具函数里求均值不是在折叠错误。
        if not except_lines and not _scope_has_error_words(scope):
            continue
        evidence = [f"aggregation: {_fmt(node)[:160]}"]
        if except_lines:
            evidence.append(
                "error_branch_feeds_input_at_line(s): "
                + ", ".join(str(n) for n in except_lines)
            )
        findings.append(
            Finding(
                rule="DATAFRAME_ERROR_FOLDED",
                path=path,
                line=node.lineno,
                message=(
                    "DataFrame/Series 聚合的输入没有排除错误样本："
                    "异常分支若给出占位值（0 或 NaN），会被当成一个正常样本计入均值"
                ),
                evidence=evidence,
            )
        )
    return findings


def analyze_source(source: str, path: str = "<string>") -> List[Finding]:
    tree = ast.parse(source, filename=path)
    findings = (
        rule_a_error_folded(tree, path)
        + rule_b_denominator_drift(tree, path)
        + rule_c_error_text_as_output(tree, path)
        + rule_d_dataframe_error_folded(tree, path)
    )
    findings.sort(key=lambda f: (f.line, f.rule))
    return findings


def analyze_file(path: str) -> List[Finding]:
    with open(path, encoding="utf-8", errors="ignore") as fh:
        return analyze_source(fh.read(), path)
