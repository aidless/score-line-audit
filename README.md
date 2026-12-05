# score-line-audit

**问题**：一个评测仓库报出的那个分数，是算出来的，还是被污染的？

本工具只看**聚合代码怎么搬数据**，不看模型本身。它打四类缺陷，每条都给出
`path:line`、能复跑的合成算例，以及一句「这会让分数往哪个方向偏」。

> 它不是「我帮你判断你的数字对不对」——那需要你的运行日志。
> 它只指出**算分那一行丢掉了一份你已经记录下来的信息**。后者可被静态验证，前者不能。

## 四条规则

| 规则 | 判什么 | 偏差方向 |
|---|---|---|
| `ERROR_FOLDED_INTO_SCORE` | 结果记录里有 error/traceback 字段，但算分表达式只读数值分、分子来源链上没有排除守卫 | 基础设施故障被计成**能力不足**（分数偏低） |
| `DENOMINATOR_DRIFT` | `pass^k` 用「全局最大 trial 数」当每任务分母 | 行数不齐时（异常、断点续跑、任务被跳过）**系统性压低**；k 超过某任务次数时折成 0 而不是「不可算」 |
| `ERROR_TEXT_AS_OUTPUT` | `except` 分支把错误文案（或空串/占位）塞进 `response_text`/`output`/`prediction` 等模型输出字段 | 下游把这段文案当作模型答错，与真答错**不可区分** |
| `DATAFRAME_ERROR_FOLDED` | `np.mean(...)` / `.mean()` / `.median()` 的输入在 `except` 分支里被赋过占位值（`[np.NAN]`、`0`、空列表），或该函数根本没排除错误样本 | 一个故障样本被当成**一个正常样本**计入均值；给 NaN 时整任务分数变 NaN |

## 用法

装成命令行（推荐，装完在任意目录可用；零运行时依赖）：

```bash
pipx install .            # 或 pip install .
scoreline --version       # 打印的版本 = scoreline/__init__.py 里的 __version__
scoreline scan path/to/harness/
```

不装也能跑（仓库根目录下）：

```bash
python3 -m scoreline scan path/to/harness/          # 有发现 exit 1；干净 exit 0；路径不存在 exit 2
                                                    # 有文件解析不了 -> exit 3（结果不完整，不算干净）
                                                    # 一个可分析的 Python 文件都没有 -> exit 3（EMPTY_CORPUS：
                                                    #   目录指错不该让 CI 变绿；确实没东西可审时加 --allow-empty）
python3 -m scoreline scan --format json  path/      # 机器可读（--json 是它的旧写法）
python3 -m scoreline scan --format sarif path/      # SARIF 2.1.0，GitHub code scanning 直接吃
python3 -m scoreline scan --write-baseline base.json path/   # 冻结存量
python3 -m scoreline scan --baseline base.json path/         # 只报新引入的
python3 -m scoreline selftest                       # 每条规则「坏例必报 + 好例不报」
python3 -m scoreline prove-red                      # 变异测试：关掉规则，断言必须变红
```

## 自证（不是装饰）

```
$ python3 -m scoreline selftest
PASS  ERROR_FOLDED_INTO_SCORE  A_bad                    expected=hit     got=hit
PASS  ERROR_FOLDED_INTO_SCORE  A_good                   expected=silent  got=silent
PASS  ERROR_FOLDED_INTO_SCORE  A_no_error_field        expected=silent  got=silent
PASS  ERROR_FOLDED_INTO_SCORE  A_cross_function_guard   expected=hit     got=hit
PASS  ERROR_FOLDED_INTO_SCORE  A_append_guard           expected=silent  got=silent
PASS  DENOMINATOR_DRIFT        B_bad                    expected=hit     got=hit
PASS  DENOMINATOR_DRIFT        B_good                   expected=silent  got=silent
PASS  ERROR_TEXT_AS_OUTPUT     C_bad_return             expected=hit     got=hit
PASS  ERROR_TEXT_AS_OUTPUT     C_good                   expected=silent  got=silent
PASS  ERROR_TEXT_AS_OUTPUT     C_ingestion_not_scoring expected=silent  got=silent
PASS  DATAFRAME_ERROR_FOLDED   D_bad                    expected=hit     got=hit
PASS  DATAFRAME_ERROR_FOLDED   D_good                   expected=silent  got=silent
SELFTEST PASS (12 cases)

$ python3 -m scoreline prove-red
MUTATION disable_rule_A: turned_red=True
MUTATION disable_rule_B: turned_red=True
MUTATION disable_rule_C: turned_red=True
MUTATION disable_rule_D: turned_red=True
PROVE-RED PASS
```

`C_ingestion_not_scoring` 这条 GREEN 用例是**被真代码抓出来的假阳性**固化的：
`content = "[BINARY DATA FILE]"` 是「读到的文件内容」，不是模型输出，含 `content`
进输出字段列表会把它判成评分缺陷。这就是为什么要有一条好例专门守它。

## 缺陷只在特定条件下咬人（必须一起讲）

分母漂移的算术后果（`scoreline/arithmetic.py`，任何人可重跑 `tests/test_arithmetic.py`）：

| 场景 | 仓库算法 | 每任务自己的 n_i |
|---|---|---|
| task1 跑满 4 次全成功，task2 只有 2 行（异常/续跑） | `pass^1 = 0.75` | `pass^1 = 1.00`，且 n=2 |
| 两个任务都跑满 4 次 | 两把尺一致 | 一致 |

**正常跑满时不会咬人。** 说「这个 harness 的分数是错的」需要它自己的运行日志；本工具不做这个判断。

### 这件事已经被离线算清楚了，不用真跑模型

`experiments/tau_bench_offline.py` 把上游 `display_metrics` 的源码按 AST 取出来原样 `exec`，
喂官方 `historical_trajectories/` 的 4 份真实 results，结论（详见 `reports/REPRO-OFFLINE.md`）：

- 那 4 次真实 run 里 `info` 带 `error` 的行数为 **0**，每任务 trial 数完全相等 →
  **已发布成绩不受这两处缺陷影响**（「没触发」，不是「不会触发」）。
- 注入故障才咬人：115 个任务里 10 个整轮 API 失败，上游 Pass^1 从 0.6043 掉到 0.5674（**−0.0370**）。
- 简单「剔除故障任务」会**抬分**（同一场景 0.6214），因为坏任务被一起删掉 ——
  正确做法是连覆盖率一起报，不是拿它替换 headline。

零 API 成本，`python3 experiments/tau_bench_offline.py --tau-bench <tau-bench 仓库>` 可重跑。
`tests/test_offline_repro.py` 有 6 条断言守着这些数字，数据来自仓库内的
`tests/fixtures/trajectories.json`（26 KB，原始 4 份文件共 50 MB 压掉了轨迹文本）
—— 所以 CI 上无网络也真跑：无语料的机器上是 **4 passed + 2 skipped**，
两条 skip 其中一条是「fixture 与原始语料逐行比对」、一条是「复刻 == 上游函数」
（后者需要上游源码），skip 都带理由，不当通过。

## 退出码（挂 CI 时按这个判）

| 码 | 含义 |
|---|---|
| 0 | 干净：所有目标文件都解析成功，且零发现 |
| 1 | 有发现 |
| 2 | 用法错误：路径不存在 |
| 3 | **不完整**：至少一个目标文件解析失败，它**没有被分析**。此时结果只是部分结果，不能当「干净」 |

`scan --format json` 输出六个键：`targets` / `parsed` / `unparsed` / `findings` /
`suppressed_inline` / `suppressed_baseline`。`targets` 是「打算扫的」，`parsed` 是
「真的扫到的」——两者不等就说明有文件被跳过。后两个键是**被抑制掉的**发现（有人替我
们判过「这条不用报」），它们不算发现，但不该消失。

### 仓库里已经有一个 CI（`.github/workflows/scan.yml`）

它跑四件事，缺一条这个 workflow 就是装饰：

| 步骤 | 挡住什么 |
|---|---|
| `pytest` | 规则行为回归 |
| `selftest` | 每条规则「坏例必报 + 好例不报」——只有坏例会报的门，靠放宽到全报也能过 |
| `prove-red` | 变异测试：关掉规则，断言必须变红。证明上面两道真的会红 |
| 自扫 → SARIF → code scanning | dogfood，同时把结果上传成 alert |

两处刻意的取舍：

- `scoreline scan` 返回 1（有发现）时**不让 job 失败**，照常上传 SARIF。有发现是个信号，
  该不该拦由 code scanning 的 alert 规则决定；在 shell 里 `exit 1` 会把信号变成红叉，
  人会开始忽略它。
- 唯一让 job 真的失败的非零码是 **3（不完整）**：有文件没解析成功时，这份 SARIF 缺了
  一部分，当基线用等于把未知当干净。

上传 SARIF 需要 `security-events: write`；公共仓库直接可用，私有仓库要先启用
GitHub Advanced Security，否则 `upload-sarif` 会 403。这条是仓库设置问题，改 YAML 救不了。

## 抑制：行内注释与 baseline

两件都是抄成熟工具的**机制**，不是抄形式（依据原文与链接见 `reports/EXTERNAL-STANDARDS.md`）。

```python
return sum(rewards) / len(rewards)  # scoreline: ignore[ERROR_FOLDED_INTO_SCORE]
```

- **带规则名才推荐**。bandit 对 `# nosec` 给的理由是：只写裸抑制，会把**以后**加到同一
  行的**别的**缺陷一起吞掉。`# scoreline: ignore`（不带中括号）也支持，抑制该行全部规则。
- 只作用于**注释所在的那一行**，不猜「附近的发现」：范围模糊的抑制没法在 code review 里逐条核。
- 规则名拼错 → stderr 打 `UNKNOWN_RULE`，且**不会**退化成「全都抑制」。
- 抑制了多少条一定打出来（`N suppressed by inline comment` / `N suppressed by baseline`）。
  静默吞掉正是本工具在审计里抓的那类毛病。全部被抑制时打 `NO_NEW_FINDINGS`，不是 `NO_FINDINGS`。

baseline 的指纹 = `sha256(规则 + 相对路径 + 该行代码文本)[:16]`，代码文本剥掉注释与空白：

| 动作 | 指纹 | 结果 |
|---|---|---|
| 加空行 / 改注释 / 重排缩进 | 不变 | 仍算已知，不报 |
| 改聚合表达式本身 | 变 | 重新报出来 |

用**行号**匹配的 baseline 一周就废（加个 import 全体漂移），所以这里用的是 SARIF
`partialFingerprints` 的同一套指纹。重复指纹按计数消耗，一个条目只吃掉一条发现。

## 射程（哪些写法认、哪些不认）

`ERROR_FOLDED_INTO_SCORE` 的守卫检测**只在一个函数作用域内**做数据流，不跨函数。
这是刻意的：跨作用域按变量名找定义会借到别的函数的守卫（假阴性）。
因此下面这些写法**会漏报**：

- 过滤在外层函数做，聚合在内层函数（`def f(xs): return avg(g(xs))`）；
- 分数由类属性/`self.` 传递，中间隔了方法调用；
- 聚合用 `np.mean(...)` / `pd.Series.mean()` / `statistics.mean(...)` / `groupby(...)`——只认 `sum(x)/len(x)` 形态；
- 错误标记存在文件之外的约定里（返回值 `None` 表示失败但没有 error 字段）。

认的过滤写法（都在 `tests/test_audit_fixes.py` 里各有一条断言）：

```python
rewards = [r.reward for r in results if r.info.get("error") is None]   # 推导式
keep = [...]; sum(keep) / len(keep)                                     # 先落变量
rewards = []
for r in results:
    if r.info.get("error") is None: rewards.append(r.reward)            # 条件 append
for r in results:
    if r.info.get("error"): continue
    rewards.append(r.reward)                                            # 先 continue
for r in results:
    if not r.info: continue
    rewards.append(r.reward)                                            # 空容器
```

反向守卫：把上面任一过滤条件删掉、或换成与被平均的量无关的条件
（`if r.temperature is not None`），必须照报——否则「沉默」只是因为我放宽到不认识缺陷了。

「这是不是分数聚合」有三处独立证据，命中任一处即判：分子名含分数词、所在函数名含
分数词、聚合结果赋给的名字含分数词。用全语料 1059 个 `.py` 实测，这条判据放过
**26/66** 个 `sum/len` 聚合点（改之前是 40/66）；剩下的多标签投票/计数量，不是分数。

**这个 26 不是漏报率**：被跳过的聚合点里，绝大多数所在文件连错误通道都没有，
A 规则本来就不该管它。只看 A 类真正适用的文件（含 error dict），106 个语料文件里
聚合点只有 **1** 个、跳过 **0** 个 —— 名字判据在实际生效的范围内没有漏。

**这组数字现在有断言锁**（`tests/test_range_metrics.py`）：66 / 26 / 40 三个数写死，
改判据或换语料会让测试变红，逼着同步改这里和审计报告的口径 —— 一次性读数留在文档里
会腐化，变成「我记得当时测过」。同一个文件还钉死了两条**曾经记错的账**（现在都纠正了）：

- `f1_list`（`lm-evaluation-harness/.../afriqa/prompt_1/utils.py:53`）曾被记成「已知漏报」。
  `f1` 进词表后它确实被认了，但那个文件 `_error_dict_sites` 为空 —— **它本来就不该报**。
  「被名字判据跳过」不等于「漏掉一个缺陷」，分母选错就会得出相反结论。现在这条测试
  同时断言两件事：名字认得出、文件仍保持沉默。
- `sum(vals)/len(vals)` 既无分数名、函数名也不像、赋值目标也没有 —— 三处证据全缺席时
  保持沉默。这是保守的代价，不是可以靠调宽修掉的东西。

反证也在这个文件里：把判据退回「只看分子名」，`function_name_kept` / `assignment_target_kept`
两例立刻翻成跳过；把 `f1` 从词表里拿掉，`f1_list` 立刻重新被放过。两条都用 `monkeypatch`
真改生产代码后跑，不是靠读代码推断。

### 规则 D 的射程与假阳边界

规则 D 不是「看见 `.mean()` 就报」。它要求**两条独立证据之一**：

1. **强证据**：聚合的输入变量在某个 `except` 分支里被赋值过（`except: scores = [np.NAN]`）。
   这种写法说明作者知道会出错，却让错误变成了一个样本。报告里会给出
   `error_branch_feeds_input_at_line(s): <行号>`，可以直接跳过去看。
2. **弱证据**：同一个函数作用域里出现 `error` 字样（列名、字典键、日志文案），
   说明这份数据本来就带错误字段，而聚合前没有排除。

两条都不成立就不报。这条限制是被真语料逼出来的：放宽到「文件里有 `except` 就算」
时，`lm_eval/api/metrics.py:266` 的 `np.mean(score_list)`（纯 exact_match 工具函数）
和 `cnn_dailymail/utils.py:120` 的 `F1.mean()`（BERTScore 张量均值）立刻被误报。

**另有两条「证据不足就沉默」，是被 tau2-bench 的假阳逼出来的**：

- 聚合的接收者来自**别的函数的返回值**（`df, n = prepare_dfs(results)`）——过滤可能写在那
  个函数里，静态看不到；
- 接收者是**在某个 `if` 里 append 出来**的（`if trial.status == SCORED: ...append(...)`）
  ——那个条件就是在筛样本，不管它用不用 `error` 这个词。

这两类如果报出来，就是在猜。代价要认：**跨函数传进来的脏数据，这条规则抓不到。**

**tau2-bench 上的实测**（660 py，HEAD `c06b07dd7c4d`）：加规则 D 后先报 2 条，逐条读源码确认
都是上面那两类证据不足，修完是 `NO_FINDINGS`。所以 tau2 的 0 不再是「不知道」，而是
「看见 2 个疑似点、判定证据不足」——见 `reports/RULE-D-2026-11-14.md`。

**语料上的实测**：1059 个文件里规则 D 命中 **16** 条，全部带强证据，且全是同一个形态 ——
`lm-evaluation-harness` 的 8 个摘要类任务模板（careqa / meddialog / mediqa_qa2019 /
medtext / meqsum / mimic_repsum / mts_dialog / olaph），每个的 `bleurt_scores` 与
`bert_scores` 在异常时被赋成 `[np.NAN]`，随后 `np.mean(...)` 直接吃进去。
`np.mean([0.5, np.nan])` 是 `nan`，所以后果不是「偏低」而是**整个任务分数变 NaN**。

## 与现成工具的关系（和 semgrep 的实测对照）

结论先说：**semgrep 表达得了形态，表达不了证据。** 完整依据在 `reports/EXTERNAL-CALIBRATION.md`，
可复算脚本是 `experiments/semgrep_comparison.py`，受试规则在 `experiments/semgrep-comparison/best.yml`
（形状枚举 + `pattern-not-inside` 排守卫，取一个熟练用户能到的上限）。

12 个 selftest 夹具上：召回 4/4（A/C/D 该报的都报了），精确 4/8。
假阳的四种成因各不相同——「守卫走两跳」「两个函数各有同名变量」「文件里根本没有 error 通道」「not-inside 没生效」。

1059 个真实文件上：

```
semgrep 57 条 / scoreline 20 条 / 交集 17 / semgrep 独有 40 / scoreline 独有 3
semgrep precision: 17/57 = 29.8%
```

- semgrep 独有的 40 条，所在文件**全部**没有 error 通道（逐文件用 `_error_dict_sites` 复算）：
  它知道「这里有 `sum(x)/len(x)` 或 `np.mean(...)`」，不知道这个仓库的分数是从哪来的。
- `ERROR_TEXT_AS_OUTPUT` 那一格交集是 **0**：semgrep 报的三个位置全在 `try:` 体内，scoreline 报的两处
  全在 `except` 的赋值/返回行。同一句意图，一个说的是「这一大块里有字符串」，另一个说的是
  「这一行把错误写成了输出」。

所以分工是清楚的：锚定字符串/硬编码之类**固定语法模式**用 semgrep（更快、有社区规则、跨语言）；
需要「前提成立吗」「守卫管的字段是不是被平均的那个」「中间变量隔了几跳」的时候，语法模式给不出答案。
这个工具只做后者，不重写前者。

## 它做不到什么

- 只看静态语法，不执行、不读运行结果。
- 判不了「某条错误文案在这个模型上到底触发了几次」——那要看日志。
- `ERROR_TEXT_AS_OUTPUT` 的赋值形态是弱信号（裸变量名），因此加了「所在函数必须涉及评分/解码」的场景约束；`return` 形态是强信号（输出字段名），不加这个约束。
- 只认 `sum(x)/len(x)`、`comb(c,k)/comb(n,k)`，以及**带错误证据**的 `.mean()`/`.median()`/`np.mean(...)` 聚合。
  pandas 的 `.agg("mean")`、`.apply(lambda ...: ...)` 内部的算术、`groupby(...).sum()` 的分母语义都不认。
- 不判「这个缺陷让某个已发布数字错了几分」——那要跑它的代码或读它的日志。
  `reports/REPRO-OFFLINE.md` 只对 tau-bench 的 `display_metrics` 做了这一步，其它仓库没做。
- 目前只支持 Python。
- SARIF 里**不写** `fixes` 与 `codeFlows`：本工具没有自动修复、也没有数据流引擎，写出来是编的。
  `level` 只有一轴（`error`/`warning`），没有 bandit 那种 `severity × confidence` 双轴——
  四条规则撑不起双轴，硬做就是假精度。

## 两把「仓库尺」不是同一把

`scoreline/arithmetic.py` 里有两个复刻函数，报告引用数字时必须写明用的是哪个：

| 函数 | 分母 | 何时与仓库行为一致 |
|---|---|---|
| `repo_pass_hat_k_strict(rows)` | `len({trial})`——严格按 `run.py:184` | 任何情况；重复 trial 时能算出 `pass^k > 1`（不是概率），用 `pass_hat_exceeding_one` 显式标出 |
| `repo_pass_hat_k(trials)` | `max(每任务行数)`——旧版近似 | 仅当 trial 编号稠密且不重复 |

重复 trial 是可达的：`run.py:59-61` 直接用 `config.task_ids` 不去重，
`tau_bench/types.py:84` 是用户可传的 `List[int]`。

## 语料是可选的

`tests/` 里依赖语料的那几条断言默认找 `~/eval-audit-corpus`，可用 `SCORELINE_CORPUS`
指向别处；找不到语料时它们**自动 skip**，其余断言照跑。所以在没有语料的机器上
`pytest -q` 是「大部分通过 + 几条 skipped」，不是失败 —— 那些 skip 说明的是
「这台机器上没东西可量」，不是「工具坏了」。

## 许可

MIT，见 [LICENSE](LICENSE)。
