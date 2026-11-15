# 外部标尺校准：这个工具在别人的坐标系里是什么

写这份文档的原因：任何自制的判据都需要一个外部参照，否则「我的规则有意义」这句话没有证据。
这里放三把标尺，每把都指明了它支撑我的哪个设计选择，以及**它撑不到哪里**。

三条标尺的类型不同，不能混着用：

| 标尺 | 类型 | 它给的是 |
|---|---|---|
| MLPerf Inference Rules | 行业评测规范 | 一套**词汇**：「跑通」与「有效」是两件事，后者有正式名字 |
| BetterBench（Stanford/NeurIPS 2024） | 学术评估框架 | 一个**结论**：评测本身需要被评，且指标要有上下界与解读说明 |
| Semgrep | 可执行的同类工具 | 一组**实测数字**：同一意图下它报什么、我报什么 |

---

## 一、MLPerf：把「跑完但无效」当成一个正式类别

原文（`https://raw.githubusercontent.com/mlcommons/inference_policies/master/inference_rules.adoc`，General rules 节）：

> **Replicability is mandatory**
> Results that cannot be replicated are not valid results.

NVIDIA 的提交文档把这件事写成了可操作的定义（`https://raw.githubusercontent.com/mlcommons/inference_results_v3.1/main/closed/NVIDIA/documentation/performance_tuning_guide.md:297`）：

> An **INVALID** result occurs when the harness finishes running successfully, but does not fulfill all of the runtime requirements to be considered valid for an official submission.

以及 LoadGen 的运行流程里有一条：跑完之后「**errors if all queries fail to complete**」——失败要报错，不是把失败算成 0 分。

**支撑我的哪个选择**：工具的三条规则判的都是「harness 跑完了、分数出来了、但这个分数不代表模型能力」——即 INVALID 的静态检测版。这条外部依据解释了为什么消息文案写的是「错误被折进分数」而不是「代码有 bug」：缺陷不在代码执行，在**结果的有效性**。

**撑不到哪里**：MLPerf 的 INVALID 判的是运行期证据（QPS 是否饱和、尾延迟是否越界、日志是否齐全），我的工具判的是源码里的聚合写法。两者共享「跑通 ≠ 有效」这个二分，但**具体的判据完全不同**，不能引用 MLPerf 来论证我的某条规则是对的。MLPerf 也明确要求「无法复现的结果无效」，而我的工具连「能否复现」都不判。

---

## 二、BetterBench：评测本身要被评，这条已经是学术共识

来源：`https://betterbench.stanford.edu/methodology.html`，论文 `BetterBench: Assessing AI Benchmarks, Uncovering Issues, and Establishing Best Practices`（Reuel et al., NeurIPS 2024）。

方法论页的事实（不是我的转述）：

- 评估范围是 **16 个基础模型 benchmark + 9 个非基础模型 benchmark，共 25 个**（Step 4 原文：「We evaluated 16 foundation-model and 9 non foundation-model benchmarks.」）
- 评分是人工的，每条准则 0/5/10/15 四档，按 Design / Implementation / Documentation / Maintenance 四阶段汇总
- Step 3 有一条自指：「we verified that our assessment, **which in itself is a benchmark**, met all of our defined criteria」

其中两条准则与这个工具直接相关：

1. **「Includes floors and ceilings for metric」** — 「The benchmark provides clear floors and ceilings for the metric(s) it uses.」理由写的是「helps users understand if a benchmark is already saturated」。
   对应我的 **B 类**（分母漂移）：`pass^k` 在每任务 trial 数不等时会算到 > 1，也就是**分数跑出了它自己的定义域**。这是「没有上下界检查」的一个具体形态。
2. **「Description of how benchmark score should or shouldn't be interpreted/used」** — 理由：「Clarifying the interpretation of benchmark scores prevents misuse」。
   对应我的 **C 类**：错误分支返回 `response_text="No response (bad request)."`，这个字符串会被当成模型的回答参与打分——**分数还在 0~1 之间，但它已经不是同一个东西了**。C 类抓的正是「分数的可解读性被悄悄破坏」。

**支撑我的哪个选择**：说明「评测代码本身值得被系统检查」不是个人口味，而是有人在 NeurIPS 上把它做成了评分体系。

**撑不到哪里**：BetterBench 判的是**文档写没写**（人读 README 与论文），我的工具判的是**代码做没做**（读 AST）。两者互补而非重叠：一个 benchmark 可以在文档里写清 floors/ceilings，代码里照样把异常算成 0 分；反过来也成立。BetterBench 的四阶段里，我的工具只落在 Implementation 的「evaluation scripts and scoring mechanisms」这一小块。

---

## 三、Semgrep：同类工具能做到哪里（实测，不是估计）

问题：既然有 semgrep 这种成熟工具，为什么还要自己写？

做法：把同一个意图写成 semgrep 规则，取一个熟练用户能到的上限——形状枚举 + `pattern-not-inside` 排守卫，共三条规则，覆盖 scoreline 的 A/C/D 三类。规则原文在 `experiments/semgrep-comparison/best.yml`。

**先看夹具（12 个 selftest case）上的表现**（semgrep 1.185.0）：

| 夹具 | 应报？ | semgrep | 说明 |
|---|---|---|---|
| `A_bad` | 是 | 报 ✅ | |
| `A_good` | 否 | **报 ❌** | 守卫走两跳：`ok = [...if error is None]` → `rewards = [r.reward for r in ok]`，`pattern-not-inside` 只认「被平均的那个名字直接由带 if 的推导式赋值」，两跳就断 |
| `A_append_guard` | 否 | 不报 ✅ | `$XS = []` 那条 not-inside 生效 |
| `A_cross_function_guard` | 1 条 | **报 2 条 ❌** | 两个函数都有 `sum(rewards)/len(rewards)`，`pattern` 不区分作用域 |
| `A_no_error_field` | 否 | **报 ❌** | 文件里根本没有 error 通道，语义判据能判「前提不成立」，语法判据不能 |
| `C_bad_return` | 是 | 报 ✅ | |
| `C_good` | 否 | 不报 ✅ | |
| `D_bad` | 是 | 报 ✅ | |
| `D_good` | 否 | **报 ❌** | `scores = [model.score(r) for r in results if r.error is None]` 已经写了守卫，但 `pattern-not-inside` 没生效（实测；机制未进一步定位） |

召回 4/4，精确 4/8。

**再看真实语料（1059 个 py，`~/eval-audit-corpus`）**，复算命令：

```
python3 experiments/semgrep_comparison.py --semgrep-json experiments/semgrep-comparison/corpus-semgrep.json
```

```
semgrep / scoreline                     semgrep  scoreline   both  sg only  sl only
-----------------------------------------------------------------------------------
a-best / ERROR_FOLDED_INTO_SCORE             14          1      1       13        0
c-best / ERROR_TEXT_AS_OUTPUT                 3          2      0        3        2
d-best / DATAFRAME_ERROR_FOLDED              40         16     16       24        0
(no semgrep rule) / DENOMINATOR_DRIFT         -          1      -        -        1
-----------------------------------------------------------------------------------
total                                        57         20     17       40        3

semgrep precision on this corpus: 17/57 (29.8%)
```

三个数字值得逐个解释，因为它们的成因不同：

- **A 类 14 vs 1**：semgrep 独有的 13 条，所在文件**全部**没有 error 通道（用 `_error_dict_sites` 逐文件复算）。它不知道「这个仓库的分数是怎么产生错误的」，只知道「这里有 `sum(x)/len(x)`」。
- **D 类 40 vs 16**：24 条差异同样全部落在没有 error 通道的文件里（按仓库：lm-evaluation-harness 16 / simple-evals 4 / SWE-bench 3 / llm-bulls-and-cows 1），是 robustness 矩阵、多标签投票、检索召回这类分聚合。而 16 条交集全是同一个真实缺陷形态：`except` 里 `scores = [np.NAN]` 后 `np.mean(scores)`。
- **C 类 3 vs 2，交集 0**：这是最有说服力的一格。semgrep 报的三处是 `chat_completion_sampler.py:65`、`o_chat_completion_sampler.py:52`、`responses_sampler.py:62`——行号全部落在 `try:` 体内（`chat_completion_sampler.py:64` 是 `try:`），而 scoreline 报的两处（`chat_completion_sampler.py:83`、`mgsm_eval.py:170`）都是 `except` 分支里的赋值/返回行。semgrep 的匹配块以 `try:` 开头，报告位置因此落在块首而不是缺陷本身；即使位置校正，那三处的 `response_text=` 也不在 except 里。同一句意图，一个说的是「这一大块里有字符串」，另一个说的是「这一行把错误写成了输出」。

**结论（只对这批语料与这三条规则成立）**：semgrep 表达得了**形态**，表达不了**证据**。它能说「这里有个模式」，说不了「这个模式所处的前提不成立」或「守卫在两跳之外」。这恰好是 scoreline 三条规则各自的判据核心：前提（有没有 error 通道）、绑定（守卫管的字段是不是被平均的那个）、两跳（append / continue / 中间变量）。

**不适用于这个结论的场景**：如果缺陷形态是固定的字符串/语法模式（比如 `# nosec` 标记、硬编码密钥），semgrep 是更好的选择——它更快、有现成社区规则、能跨语言。本项目不重写那些。

---

## 四、合并起来看：这个工具的位置

用一句话说：**它是「评测结果有效性」这一层的静态检查器，不是一个通用 linter。**

三把标尺各支撑一层：

- 概念层（MLPerf）：跑通 ≠ 有效，这是个正式类别 → 工具的 `EXIT_INCOMPLETE=3` 与「NO_FINDINGS 不能覆盖没分析」的设计来自这里
- 问题层（BetterBench）：评测本身要被评，指标要有界、分数要能被正确解读 → 四条规则判的正是这两件事的代码侧
- 工具层（Semgrep 实测）：现成工具停在语法模式，跨不过前提与数据流 → 这是自研的必要性证据，也是射程的边界

**没有证据的部分**：没有任何外部来源说「这四条规则抓住了评测代码的主要问题」。它们是从一个 1059 文件的语料里读出来的，语料只有 5 个仓库。外部共识只到「这件事值得做」，不到「这么做就够了」。
