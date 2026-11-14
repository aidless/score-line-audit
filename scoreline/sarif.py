"""SARIF 2.1.0 输出。

为什么用它：SARIF 是 OASIS 标准，GitHub code scanning / 各家 IDE 直接吃，
一条 `upload-sarif` 就能进 PR 注解。自己发明 JSON 格式没人接。

字段取舍有实测依据（不是凭印象）：
  - 每个 run 必须有 `tool`，其中只有 `tool.driver.name` 是必填（`runs: [{}]` 会被
    OASIS 官方 schema 判 INVALID，`{tool:{driver:{name}}}` 才是合法最小值）。
  - `results[]` 里 `ruleId` + `ruleIndex` + `level` + `message.text` + `locations`
    是最小可消费集；`ruleIndex` 必须指向 `rules[]` 里 id 相同的那个（schema 不查这个
    一致性，但消费方按它取规则元数据，错位就等于挂错规则）。
  - `partialFingerprints` 是「同一处发现跨运行识别」的官方字段，baseline 抑制靠它。
  - `uriBaseId: "%SRCROOT%"`：uri 给相对路径，GitHub 侧才认。
"""
from __future__ import annotations

from typing import List, Tuple

from .rules import RULE_IDS, RULE_META, Finding

# 没有公开托管地址，就不编一个：`.invalid` 是保留 TLD，明确表示「这里没有真地址」。
INFORMATION_URI = "https://scoreline.invalid/"
FINGERPRINT_KEY = "scorelineFingerprint" + "/v1"


def _rule_object(rule_id: str) -> dict:
    meta = RULE_META[rule_id]
    return {
        "id": rule_id,
        "name": meta["name"],
        "shortDescription": {"text": meta["shortDescription"]},
        "defaultConfiguration": {"level": meta["level"]},
        "helpUri": f"{INFORMATION_URI.rstrip('/')}/rules/{rule_id}",
    }


def to_sarif(pairs: List[Tuple[Finding, str]], tool_version: str) -> dict:
    """pairs = [(发现, 指纹)]；只放未抑制的发现。"""
    results = []
    for finding, fp in pairs:
        level = RULE_META.get(finding.rule, {}).get("level", "warning")
        results.append({
            "ruleId": finding.rule,
            "ruleIndex": RULE_IDS.index(finding.rule) if finding.rule in RULE_IDS else 0,
            "level": level,
            "message": {"text": finding.message},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": finding.path, "uriBaseId": "%SRCROOT%"},
                    "region": {"startLine": max(1, finding.line)},
                }
            }],
            "partialFingerprints": {FINGERPRINT_KEY: fp},
            "properties": {"evidence": list(finding.evidence)},
        })

    return {
        "$schema": "https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/schemas/"
                   "sarif-schema-2.1.0.json",
        "version": "2.1.0",
        "runs": [{
            "tool": {
                "driver": {
                    "name": "scoreline",
                    "informationUri": INFORMATION_URI,
                    "version": tool_version,
                    "rules": [_rule_object(r) for r in RULE_IDS],
                }
            },
            "results": results,
        }],
    }
