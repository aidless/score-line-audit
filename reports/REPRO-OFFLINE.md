# 离线复算：那两处缺陷到底改没改已发布的分数

本文回答审计报告（`AUDIT-2026-11-12.md`）§5 里挂着的第一个「没做」：

> 4 条发现**没有验证是否改变 tau-bench 已发布成绩**（那需要真跑 200+ episodes）。

结论先说：**不需要真跑模型。** 上游把聚合逻辑写成了一个纯函数，只要有`results` 列表就能复算；
而官方仓库自带 4 份真实 run 的结果落盘文件。两样加起来，这件事零 API 成本就能判。

复现命令：

```bash
python3 experiments/tau_bench_offline.py --tau-bench ~/eval-audit-corpus/tau-bench
```

---

## 一、为什么能离线

`tau_bench/run.py:180`：

```python
def display_metrics(results: List[EnvRunResult]) -> None:
    ...
    num_trials = len(set([r.trial for r in results]))      # :184
    rewards = [r.reward for r in results]                  # :185
    avg_reward = sum(rewards) / len(rewards)               # :186
    ...
            sum_task_pass_hat_k += comb(c, k) / comb(num_trials, k)   # :198
```

它只读 `result.task_id / .trial / .reward`，只 print 不返回。所以：

- 输入可以伪造，不需要模型；
- 因为它不返回，脚本用 `ast.get_source_segment` 把**这个函数原样取出来 exec**，
  再捕获 stdout 解析 —— 跑的是它的代码，不是我的复写。这一点由
  `tests/test_offline_repro.py:55` 的断言守住（我复刻的 `repo_pass_hat_k_strict` 与它逐 k 相等）。

材料在 `historical_trajectories/`：

| 文件 | 行数 | 任务 | 每任务 trial | reward 分布 | info 带 error 的行 |
|---|---|---|---|---|---|
| `gpt-4o-airline.json` | 200 | 50 | 4 | 1.0: 84 / 0.0: 116 | **0** |
| `gpt-4o-retail.json` | 460 | 115 | 4 | 1.0: 278 / 0.0: 182 | **0** |
| `sonnet-35-new-airline.json` | 400 | 50 | 8 | 1.0: 184 / 0.0: 216 | **0** |
| `sonnet-35-new-retail.json` | 920 | 115 | 8 | 1.0: 637 / 0.0: 283 | **0** |

---

## 二、已发布数字受不受影响：不受

`error` 行数为 0，意味着「错误被折叠进分数」（A 类）在这 4 次 run 上根本没有触发 —— **没有实际后果**，
但这是「没触发」，不是「不会触发」。

分母漂移（B 类）也不触发：4 份文件里每个任务的 trial 数**完全相等**（4 或 8），
于是 `len(set(trial))` 与「每任务各自的行数」同值，两把尺给出同一个数。

复算与 README 公布值的对照（README 只给三位小数，差在半格 5e-4 内算同一批数）：

| 文件 | Pass^1 | Pass^2 | Pass^3 | Pass^4 |
|---|---|---|---|---|
| `sonnet-35-new-airline` | 0.4600 ✓ | 0.3257 ✓ | 0.2625 ✓ | **0.2243 ≠ 0.225** |
| `gpt-4o-airline` | 0.4200 ✓ | 0.2733 ✓ | 0.2200 ✓ | 0.2000 ✓ |
| `sonnet-35-new-retail` | 0.6924 ✓ | 0.5761 ✓ | 0.5089 ✓ | 0.4622 ✓ |
| `gpt-4o-retail` | 0.6043 ✓ | 0.4913 ✓ | 0.4304 ✓ | 0.3826 ✓ |

16 格里 15 格在半格内，**只有一格超出：`sonnet-35-new-airline` 的 Pass^4，差 −0.0007**。
这个差不是四舍五入能解释的（半格 0.0005）。最可能的解释是这份 `historical_trajectories`
与最终 leaderboard 不是同一批轨迹 —— **但这只是解释，不是证据**，所以如实标注：
这 4 份文件复现不出 README 的那一格，其余全部吻合。
`tests/test_offline_repro.py:93` 把「恰好只有这一格超格」钉成断言：一旦数据或算法变了，
断言会红，逼人重新解释。

---

## 三、缺陷什么时候咬人：只在 except 被触发时

这是本节的核心。**复现 leaderboard 永远证明不了缺陷有后果** —— 顺利跑完的 run 既不产生
error 行，也不会让某任务少一行，两个前提都不成立。

要让它咬人必须人为注入。脚本对 `gpt-4o-retail`（115 任务 × 4 trials）的 task 0 做两种注入：

| 场景 | 指标 | 原始 | 上游（故障算答错） | 上游偏差 |
|---|---|---|---|---|
| 4 次里失败 2 次 | Pass^1 | 0.6043 | 0.6022 | −0.0022 |
| 4 次里失败 2 次 | Pass^2 | 0.4913 | 0.4899 | −0.0014 |
| 4 次全失败 | Pass^1 | 0.6043 | 0.6000 | −0.0043 |
| 4 次全失败 | Average reward | 0.6043 | 0.6000 | −0.0043 |

单任务故障只挪动千分位，容易被读成「无所谓」。放大到 10 个任务（8.7%）整轮失败：

| 指标 | 原始 | 上游（故障算答错） | 上游偏差 |
|---|---|---|---|
| Average reward | 0.6043 | 0.5674 | −0.0370 |
| Pass^1 | 0.6043 | 0.5674 | −0.0370 |
| Pass^2 | 0.4913 | 0.4594 | −0.0319 |
| Pass^3 | 0.4304 | 0.4022 | −0.0283 |
| Pass^4 | 0.3826 | 0.3565 | −0.0261 |

**0.037 已经进入会影响结论的量级** —— 两个模型的 Pass^1 差经常就在这个数量级内。

### 一个必须说清的陷阱：简单剔除不是答案

「把故障任务从分母里删掉」这一栏跑出来是 **0.6214**，比原始的 0.6043 **更高**。
因为被剔除的 10 个任务里，有 5 个原本 `c = 0`（本来就做不出来），一起被删掉了 ——
这是选择偏差，不是修正。

所以正确做法不是用它替换 headline，而是**连覆盖率一起报**：

> Pass^1 = 0.6214 on 105/115 tasks，另有 10 个任务因基础设施故障无读数。

两列对照才说明白：上游的偏差是「把基础设施故障算成模型能力差」，
简单剔除的偏差是「把坏样本删掉」。`tests/test_offline_repro.py:83` 把「剔除会抬分」
钉成断言 —— 防止后来有人把它当修正方案直接采用。

---

## 四、四条路径的成本与证明力

| 路线 | 成本 | 能回答什么 | 证明力 |
|---|---|---|---|
| **S0 官方轨迹离线复算** | 0（已跑，本文 §2） | 已发布数字受不受影响 | 高（同一批 results，且跑的是上游函数） |
| **S1 原函数 + 注入故障** | 0（已跑，本文 §3） | 缺陷咬人时偏多少 | 高（确定性、可重跑） |
| S2 真机跑任务子集（`--task-ids` + 网关） | 数十分钟 + 少量 API | 能不能端到端跑通 | **低**：正常跑完不触发 except，等于复制 S0 的结论 |
| S3 真机跑全量 200/460 episodes | 数小时 + 大量 API | 上游 leaderboard 能不能复现 | **低**（对缺陷而言）：同上，且引入新噪声 |

S2/S3 唯一的价值是「拿到一份自己产的 results 文件」，而 S0 已经有 4 份官方的了。
所以对「缺陷有没有后果」这个问题，投入真机是**用最贵的方式得到最弱的证据**。

---

## 五、边界（没做到的）

- **没有验证 README 那格 Pass^4 的偏差来自哪里**。只证明了「4 份轨迹复现不出它」，没有找到发布用的原始日志。
- 注入是**合成**的：真实 API 失败的 `info` 除 `error`/`traceback` 外可能还带别的键，本脚本只按这两个键判错误。
- 只覆盖 `tau-bench` 的 `display_metrics`。上游 README 已声明该仓库任务 outdated、推荐 τ³-bench（`tau2-bench`）；
  新仓库的聚合逻辑没有审。
- 「修正算法」是本文为对照写的（`experiments/tau_bench_offline.py` 的 `compute_corrected`），
  不是任何上游仓的代码。

---

## 六、这些数字怎么在 CI 上活着

原始 4 份轨迹共 **50 MB**（每行还带完整的 `traj` 文本），vendored 进仓库不现实；
而断言只需要 `(task_id, trial, reward, 是否带 error)` 四元组。
`experiments/make_trajectories_fixture.py` 把它们压成 `tests/fixtures/trajectories.json`
（**26 201 字节**，1980 行），并记下每个源文件的 sha256：

| 文件 | 行数 | error 行 | sha256 前 12 位 |
|---|---|---|---|
| `sonnet-35-new-airline.json` | 400 | 0 | `fe62fcd514b8` |
| `gpt-4o-airline.json` | 200 | 0 | `e9e6c0297660` |
| `sonnet-35-new-retail.json` | 920 | 0 | `0df526398e9d` |
| `gpt-4o-retail.json` | 460 | 0 | `df0170789483` |

于是断言分两档：

- **4 条全环境可跑**（CI 上真跑）：error 行为 0、注入会压分、简剔除会抬分、恰好一格超半格。
  前三条的口径是「上游等价算法」= `repo_pass_hat_k_strict` + 全行平均，与真函数的等值由第 5 条守。
- **2 条 skip 并说明理由**：`test_vendored_fixture_matches_corpus`（fixture 是否还等于原始语料）
  与 `test_replica_matches_upstream_function_on_every_file`（要 exec 上游源码）——
  两条都需要本机语料。实测 `HOME=/tmp/emptyhome` 下是 **4 passed + 2 skipped**。

这样 CI 不会因为「没有语料所以全 skip」而变成假绿，也不会把 50 MB 数据塞进仓库。

---

## 七、下游已经修了（别把历史问题当现状讲）

tau-bench 的 README 自己声明 outdated、推荐 τ³-bench（`tau2-bench`）。查了新仓
（HEAD `c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4`，660 个 `.py`）：

- **分母漂移已修**：`src/tau2/metrics/agent_metrics.py:178` 在 `groupby("task_id")` 内用
  `len(df)` 当分母；`:125` 不可算时 `raise ValueError`；`:156-166` 把 `max_k` 收缩到最小任务行数并 warn。
- **错误折叠已修**：`:139-145` 显式过滤 `TerminationReason.INFRASTRUCTURE_ERROR` 并打印
  `Excluding N infrastructure error simulation(s) from metrics.`；`avg_reward`（`:239`）用过滤后的 df；
  `infra_error_count`（`:28`）单独计量。

注意两件事：

1. `scoreline scan /tmp/tau2-bench` 报 `NO_FINDINGS (660 files)`，**但这个 0 不是证据** ——
   新仓用 pandas 聚合，在射程外。上面那两条是人工读代码确认的。
2. 我的 `compute_corrected` 在 k 上限上不如新仓严格：我只在 `n_i >= k` 的任务上平均，
   新仓直接把 `max_k` 收到 `min_i n_i`。两者都避免把不存在的试验折成 0，但不是同一个数。

所以本文所有「缺陷的代价」只对 **tau-bench 旧仓**成立。对外叙述必须带这句限定。

## 七之二、对照：tau2 的指标层怎么处理「不知道」

上一节说 tau2 把 tau-bench 那两处缺陷都修了。进一步看它的质量指标，会发现那不是两处
孤立补丁，而是一条一致的写法：**能算就算，不能算就说不能算，绝不折成一个数**。

三个例子（都在 `/tmp/tau2-bench`，HEAD `c06b07dd7c4d`）：

| 位置 | 写法 | 如果不这么写会怎样 |
|---|---|---|
| `src/tau2/metrics/call_quality.py:124-130` | `interaction_outcome` 返回三态 `FAIL` / `PASS` / `UNSCORED`；`if failed + unknown < 2: return PASS`，否则 `UNSCORED` | 把 `unknown` 当 0 就是「没测出来 = 通过」，分数虚高 |
| `src/tau2/metrics/call_quality.py:174-176` | `if not (_complete(naturalness) and _complete(fidelity)): return len(eligible), None` | 评委没跑完就按 0 个 issue 算，等于白送分 |
| `src/tau2/metrics/agent_metrics.py:139-145` | 显式剔除 `INFRASTRUCTURE_ERROR` 并 `logger.warning("Excluding N ...")` | 基础设施崩了算模型答错，就是 tau-bench 那条 A 类缺陷 |

**这就是「修好了的仓长什么样」的具体样子**：不是把 `sum/len` 改对，而是让「不可计分」
成为一个能向上传播的值（`None` / `UNSCORED`），并且剔除时留下日志。

反过来说，这也标出了本工具的边界：它抓的是**二值折叠**（错误 → 0 分、异常 → 占位值）。
像 tau2 这种三态设计，工具不该报 —— 事实也是 0 命中。但**「0 命中」在这里仍然不等于
「设计正确」**：工具只看得见「有没有排除」，看不见「未计分该不该向上传播」。
后者要靠人读。

所以两个仓放在一起才是完整的证据：
- tau-bench 旧版：`sum(rewards)/len(rewards)` + `len(set(trial))` → 工具报 2 条，离线复算证明注入后真的会改分；
- tau2 新版：同一个位置改成分组 + 剔除 + 三态 → 工具 0 条，人工读代码确认修法成立。
