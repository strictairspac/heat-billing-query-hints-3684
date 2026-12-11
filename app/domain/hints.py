from collections import defaultdict
from dataclasses import dataclass
import re
import unicodedata


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z0-9-]{2,35}", value):
        raise ValueError("账期、案号或指引号无效")
    return value


def phrase(value):
    if not isinstance(value, str) or len(value) > 140:
        raise ValueError("检索短语须为 140 字内文本")
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold()))


def vocabulary(value):
    chunks = value.split()
    single = set(chunks)
    pairs = {f"{a} {b}" for a, b in zip(chunks, chunks[1:])}
    cjk = {word[start:start+2] for word in chunks for start in range(len(word) - 1)
           if all("\u3400" <= ch <= "\u9fff" for ch in word[start:start+2])}
    return single | pairs | cjk


@dataclass(frozen=True)
class Closure:
    item: str
    unit: str
    complaint: str

    @classmethod
    def parse(cls, row):
        return cls(identifier(row["hint"]), identifier(row["unit_bucket"]), phrase(row["query_phrase"]))


def suggestable(records, period):
    # A building unit contributes at most once for the same phrase and hint.
    evidence = defaultdict(set)
    for row in records:
        if row.get("kind") != "closure" or row.get("period") != period or row.get("settled") is not True:
            continue
        try:
            closed = Closure.parse(row)
        except (TypeError, KeyError, ValueError):
            continue
        if closed.complaint:
            evidence[closed.complaint, closed.item].add(closed.unit)
    return evidence
