# 他山之石：score-line-audit v0.3 照抄了哪些外部做法，没抄哪些

写这份是为了让「我们抄了业界标准」这句话可核验：每条依据给出**原文与大可复算的验证命令**，
而不是「据我所知业界都这么做」。

---

## 一、SARIF 2.1.0（结果格式）

**依据（原样落盘，不是转述）**

- 官方 schema：`https://raw.githubusercontent.com/oasis-tcs/sarif-spec/main/sarif-2.1/schema/sarif-schema-2.1.0.json`
  存为 `schema/sarif-schema-2.1.0.json`，112768 字节，
  `sha256 = c3b4bb2d6093897483348925aaa73af03b3e3f4bd4ca38cef26dcb4212a2682e`
  （`tests/test_external_standards.py::test_vendored_schema_is_the_official_oasis_file` 钉住这个值，
  换文件必须显式改常量）。
- 文件头 `$id` / `id` 指向 `https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata0…`，即 OASIS 标准件。

**我实际验到的（不是读文档读来的）**

用 `jsonschema.Draft4Validator` 对三份文档求解，结论是硬读数：

| 文档 | 判定 | 报错 |
|---|---|---|
| `{"version":"2.1.0","runs":[]}` | VALID | — |
| `{"version":"2.1.0","runs":[{}]}` | **INVALID** | `'tool' is a required property` |
| `runs:[{tool:{driver:{name:"scoreline"}}}]` | VALID | — |

→ 每个 run 必须有 `tool`，而 `tool.driver.name` 是其中**唯一**必填内容。所以最小可消费
SARIF 比想象中小得多，不需要为了"看起来完整"去编 `rules[].help`、`invocations` 这些。

**拿它验我们的真实输出**：`python3 -m scoreline scan <corpus> --format sarif` → 5151 字节，
0 schema errors，4 条 results，3 条 rules（`ERROR_FOLDED_INTO_SCORE` 取 `error`，另两条 `warning`）。

**抄的机制**：`ruleId` + `ruleIndex` + `level` + `message.text` + `locations[].physicalLocation
.artifactLocation{uri,uriBaseId:"%SRCROOT%"}` + `partialFingerprints`。
`ruleIndex` 必须指向 `rules[]` 里 id 相同的项——schema 不查这一致性，但消费方按它取元数据，
错位等于挂错规则，所以另有断言钉死。

**没抄**：`fixes`（没有自动修复）、`codeFlows`（没有数据流引擎）、`invocations`（没有分阶段执行）。
写这些字段只是好看，消费方会当真。

> 另：`https://docs.github.com/en/code-security/.../sarif-support` 抓到了页面但正文被截断，
> 只够确认"GitHub 有 SARIF 支持页"，**没有**用它做任何判据。

---

## 二、bandit `# nosec`（行内抑制）

**依据**：`https://bandit.readthedocs.io/en/latest/config.html`，原文：

> the line can be marked with a `# nosec` and any results associated with it will not be reported.

> Because multiple issues can be reported for the same line, specific tests may be provided to
> suppress those reports. This will cause other issues not included to be reported. This can be
> useful in preventing situations where a `nosec` comment is used, but a separate vulnerability
> may be added to the line later causing the new vulnerability to be ignored.

文中示例：`self.process = subprocess.Popen(...)  # nosec B602, B607`，且支持写全名
（`# nosec assert_used`）。

**抄的机制**：① 抑制可点名规则；② 同名/裸抑制也保留（有人真要）；③ 官方那句理由就是
我们"必须支持点规则名"的依据——**不是为了精确，是为了防止未来新增被一起吞掉**。

**加严的一条（我们的选择，不是抄的）**：拼错规则名要打 `UNKNOWN_RULE` 到 stderr 且**不**退化成
"全都抑制"。bandit 未在此处明说，我们按"抑制失效必须可见"处理。

---

## 三、ruff（严重度与退出码约定）

**依据**：`https://docs.astral.sh/ruff/linter/`，原文：

> `--exit-zero` will cause Ruff to exit with a status code of 0 even if violations were found.
> Note that Ruff will still exit with a status code of 2 if it terminates abnormally.

> This convention mirrors that of tools like ESLint, Prettier, and RuboCop.

**抄的机制**：退出码要能区分「有发现」「用法错」「没跑完」。我们已有 0/1/2/3，v0.3 把 3 的
语义写死为"有不完整"，并在 `--write-baseline` 遇到解析失败时也返回 3（不拿不完整的基线冒充存量）。

**没抄**：`severity × confidence` 双轴。三条规则撑不起两个独立维度，做出来是假精度；
只留 `level` 一轴。

---

## 四、没照抄的与理由

| 做法 | 出处 | 为什么不做 |
|---|---|---|
| SARIF `suppressions` 字段 | SARIF 2.1.0 | 被抑制的结果直接不输出，比"输出再标 suppressed"更不容易被下游误算成发现 |
| `codeFlows` / taint 追踪 | CodeQL 类工具 | 需要真正的数据流引擎；我们只有作用域内的 3 跳名字追踪，写出来是假装 |
| `--exit-zero` 开关 | ruff | 会让 CI 里"有发现"变成无声；需要它的人可以用 `\|\| true`，不必由工具内置 |
| 自动修（`--fix`） | ruff/bandit | 这三类缺陷的正确改法是"用你的错误语义决定怎么过滤"，工具猜不出来 |

---

## 五、这次改造留下的可复算读数

```
python3 -m pytest tests/ -q                                  -> 68 passed（改前 50）
python3 -m scoreline selftest                                 -> SELFTEST PASS (10 cases)
python3 -m scoreline prove-red                                -> PROVE-RED PASS（3/3 变异变红）
python3 -m scoreline scan .                                   -> NO_FINDINGS (12 file(s) parsed)
python3 -m scoreline scan <corpus>                            -> 4 finding(s) in 1059 file(s) parsed
python3 -m scoreline scan <corpus> --format sarif             -> OASIS schema 校验 0 errors
python3 -m scoreline scan <corpus> --write-baseline /tmp/b.json -> BASELINE_WRITTEN: 4
python3 -m scoreline scan <corpus> --baseline /tmp/b.json     -> NO_NEW_FINDINGS + 4 suppressed by baseline
```

**过程中自己被咬到一次**（值得记）：`test_suppressed_count_is_printed_not_silently_swallowed`
最初写 `assert "suppressed" in r.stdout.lower()` —— pytest 的 `tmp_path` 目录名里就带这个测试名
（`.../test_suppressed_count_is_pr0/bad.py`），断言在功能**没实现**时也通过了，假绿。改成
正则 `\b\d+ suppressed\b` 后才真红。这类"断言在自己造的环境里被满足"的坑，和审计里抓的
「错误被算成答错」是同一族的：**取错了底物**。
