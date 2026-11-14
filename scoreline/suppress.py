"""行内抑制与 baseline —— 两件都是照抄成熟工具的做法，理由记在这里。

**行内抑制**（抄 bandit 的 `# nosec B602, B607`）：
  - 必须能点规则 id。bandit 官方给的理由就是「只写 `# nosec` 会把以后新增到同一行的
    别的缺陷一起吞掉」——所以裸抑制是允许的（有人真要），但带 id 才是推荐的默认。
  - 只作用于**注释所在的那一行**。不猜「附近的发现」：范围模糊的抑制等于没有抑制，
    而且没法在 code review 里逐条核对。
  - 拼错的规则名不能静默变成「全都抑制」，必须打 `UNKNOWN_RULE` 到 stderr。

**baseline**（抄 semgrep 的 diff-aware / 各家 baseline JSON 的思路）：
  - 存量代码上静态工具的第一天，历史发现必须能冻结，否则这个数字没人看。
  - 冻结靠指纹，不靠行号：行号会随加空行、改 import 漂移，行号式 baseline 一周就废。
    SARIF 里 `partialFingerprints` 就是为这件事准备的字段，这里用同一套指纹。
  - 指纹 = sha256(规则 + 相对路径 + 该行代码文本)，代码文本**剥掉注释与空白**：
      * 加空行 / 加注释 -> 指纹不变 -> 仍算已知
      * 真的改了聚合表达式 -> 指纹变 -> 重新报出来（这才该看）
  - 重复指纹按计数消耗，一个 baseline 条目只吃掉一条发现，不会顺手吃掉同址的第二条。
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import tokenize
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .rules import RULE_IDS

# `# scoreline: ignore` / `# scoreline: ignore[RULE]` / `# scoreline: ignore[A,B]`
IGNORE_RE = re.compile(r"#\s*scoreline:\s*ignore\b\s*(?:\[(?P<rules>[^\]]*)\])?")

_SKIP_TOKENS = frozenset({
    tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE,
    tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER,
})


def _tokens(source: str):
    return tokenize.generate_tokens(io.StringIO(source).readline)


def inline_ignores(source: str) -> Tuple[Dict[int, set], List[Tuple[int, str]]]:
    """返回 ({行号: {规则名...}}, [(行号, 拼错的规则名)])。

    用 tokenize 取 COMMENT 而不是正则扫全文：字符串字面量里的 `#` 不能算注释
    （`"No response (#503)"` 这类文案在评测代码里很常见）。
    """
    ignores: Dict[int, set] = {}
    unknown: List[Tuple[int, str]] = []
    try:
        for tok in _tokens(source):
            if tok.type != tokenize.COMMENT:
                continue
            m = IGNORE_RE.search(tok.string)
            if not m:
                continue
            line = tok.start[0]
            raw = m.group("rules")
            names = [] if raw is None else [n.strip() for n in raw.split(",") if n.strip()]
            if not names:
                ignores.setdefault(line, set()).update(RULE_IDS)
                continue
            for name in names:
                if name in RULE_IDS:
                    ignores.setdefault(line, set()).add(name)
                else:
                    unknown.append((line, name))
    except (tokenize.TokenError, IndentationError):
        # 解析不了的文件本来就会走 unparsed 分支，这里返回空即可，不要假装抑制成功
        return {}, []
    return ignores, unknown


def code_lines(source: str) -> List[str]:
    """每行的「代码文本」：只有 token，没有注释/缩进/空白差异。"""
    per_line: Dict[int, List[str]] = {}
    try:
        for tok in _tokens(source):
            if tok.type in _SKIP_TOKENS:
                continue
            per_line.setdefault(tok.start[0], []).append(tok.string)
    except (tokenize.TokenError, IndentationError):
        return [ln.split("#", 1)[0].strip() for ln in source.splitlines()]
    return [" ".join(per_line.get(i, [])) for i in range(1, source.count("\n") + 2)]


def fingerprint(rule: str, relpath: str, line: int, lines: List[str]) -> str:
    text = lines[line - 1] if 0 < line <= len(lines) else ""
    raw = f"{rule}\x00{relpath}\x00{text}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def load_baseline(path: str) -> Counter:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = data.get("findings") if isinstance(data, dict) else data
    if entries is None:
        raise ValueError(f"baseline 文件没有 findings 字段: {path}")
    fps = []
    for item in entries:
        fps.append(item["fingerprint"] if isinstance(item, dict) else str(item))
    return Counter(fps)


def write_baseline(path: str, entries: List[dict]) -> None:
    payload = {
        "version": 1,
        "tool": "scoreline",
        "note": "指纹 = sha256(rule + 相对路径 + 该行代码文本)[:16]；行号漂移不影响，代码改了就失配。",
        "findings": entries,
    }
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def relpath_uri(path: Path, base: Path) -> str:
    try:
        rel = path.resolve().relative_to(base.resolve())
    except ValueError:
        rel = Path(path.name)
    return rel.as_posix()


def common_base(paths: List[Path]) -> Optional[Path]:
    if not paths:
        return None
    if len(paths) == 1:
        return paths[0].parent if paths[0].is_file() else paths[0]
    try:
        import os

        return Path(os.path.commonpath([str(p.resolve()) for p in paths]))
    except ValueError:  # Windows 跨盘符等
        return None
