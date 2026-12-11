"""夜班交班单：新旧两版检索指引的退回占比变化。

业务规则（砂井供热夜班复查）：

* 交班单只签一个变化值 ``change = 新版退回占比 - 旧版退回占比``。
* 变化为正（上升）时，当晚复查名额给新版；持平或下降时，名额留给旧版。
* 变化值一律用 :class:`fractions.Fraction` 精确比较后再转成 JSON 浮点，
  绝不先把占比四舍五入到固定小数位——``1/1601`` 与 ``1/1600`` 保留六位
  小数都会变成 ``0.000625``，正是旧交班查询误报“两版持平”的原因。
* 每张交班单是签出时刻的不可变快照；同号（同一 Idempotency-Key）重试由
  :func:`app.journal.once` 读回签出时的整张单，换号开单才按最新回执重算。
* 退回回执按回执编号去重，同一张回执重送只计一次。
"""

from fractions import Fraction
from uuid import uuid4

from app.errors import BusinessError, Conflict, Missing
from app.jsoncodec import dump, integer, load, object_value, text

OLD = "old"
NEW = "new"
VERSIONS = (OLD, NEW)
VERSION_LABELS = {OLD: "旧版", NEW: "新版"}

#: 变化方向
UP = "up"
DOWN = "down"
FLAT = "flat"

#: 复查目标决策
REVIEW_NEW = "review_new"
REVIEW_OLD = "review_old"

DIRECTION_LABELS = {UP: "上升", DOWN: "下降", FLAT: "持平"}
DECISION_LABELS = {REVIEW_NEW: "复查新版", REVIEW_OLD: "复查旧版"}
RULE_TEXT = "新版退回占比上升则复查新版；持平或下降时，当晚唯一复查名额留给旧版。"

#: 换版当天早班签字时的两版检索量（故事基线）
STORY_OLD_SEARCHES = 1601
STORY_NEW_SEARCHES = 1600
STORY_OLD_SIGN_RECEIPT = "OLD-RETURN-SIGN-1"
STORY_NEW_SIGN_RECEIPT = "NEW-RETURN-SIGN-1"
STORY_OLD_SUPPLEMENT = "OLD-RETURN-SUPPLEMENT-1"
STORY_NEW_LATE = "NEW-RETURN-LATE-1"

_VERSION_ALIASES = {
    "old": OLD,
    "old_version": OLD,
    "old-version": OLD,
    "old_edition": OLD,
    "legacy": OLD,
    "previous": OLD,
    "prior": OLD,
    "v1": OLD,
    "version1": OLD,
    "edition1": OLD,
    "first": OLD,
    "旧版": OLD,
    "上一版": OLD,
    "老版": OLD,
    "旧版本": OLD,
    "new": NEW,
    "new_version": NEW,
    "new-version": NEW,
    "new_edition": NEW,
    "current": NEW,
    "latest": NEW,
    "active": NEW,
    "v2": NEW,
    "version2": NEW,
    "edition2": NEW,
    "second": NEW,
    "新版": NEW,
    "当前版": NEW,
    "新版本": NEW,
}

_SEARCH_KEYS = (
    "searches", "search_count", "search_total", "search_total_count",
    "retrievals", "retrieval_count", "guidance", "guidance_count",
    "issued", "issuance_count", "count",
)
_RETURN_KEYS = (
    "returns", "return_count", "return_total", "returned", "returned_count",
    "rejections", "rejection_count", "reject_count", "receipts", "receipt_count",
)


def normalize_version(value, field="version"):
    """把中英文/别名的版本标识规范成 ``"old"`` 或 ``"new"``。"""
    if not isinstance(value, str) or not value.strip():
        raise BusinessError(f"{field} must name old or new version")
    raw = value.strip()
    mapped = _VERSION_ALIASES.get(raw)
    if mapped is None:
        key = raw.lower().replace(" ", "_").replace("-", "_")
        mapped = _VERSION_ALIASES.get(key)
    if mapped is None:
        raise BusinessError(f"Unknown handover version: {value!r}")
    return mapped


def optional_text(value, name, maximum=120):
    if value is None:
        return ""
    return text(value, name, maximum)


def parse_counts(raw, side):
    """从多种常见形状中取出 ``(searches, returns)`` 两个非负整数。"""
    if isinstance(raw, dict):
        searches = None
        for key in _SEARCH_KEYS:
            if key in raw:
                searches = integer(raw[key], f"{side}.{key}", 0)
                break
        returns = None
        for key in _RETURN_KEYS:
            if key in raw:
                returns = integer(raw[key], f"{side}.{key}", 0)
                break
        if searches is None:
            raise BusinessError(f"{side} version counts must include the search count")
        if returns is None:
            raise BusinessError(f"{side} version counts must include the return count")
    elif isinstance(raw, (tuple, list)) and len(raw) == 2:
        searches = integer(raw[0], f"{side}.searches", 0)
        returns = integer(raw[1], f"{side}.returns", 0)
    else:
        raise BusinessError(f"{side} version counts must be an object with searches and returns")
    if searches <= 0:
        raise BusinessError(f"{side} searches must be a positive integer")
    if returns > searches:
        raise BusinessError(f"{side} returns ({returns}) cannot exceed searches ({searches})")
    return searches, returns


def exact_fraction(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator}


def rate_block(version, searches, returns, rate):
    return {
        "version": version,
        "label": VERSION_LABELS[version],
        "searches": searches,
        "returns": returns,
        "return_rate": float(rate),
        "return_rate_exact": exact_fraction(rate.numerator, rate.denominator),
    }


def evaluate(old_counts, new_counts):
    """计算交班单变化值与升降方向（纯函数，精确有理数）。

    ``old_counts`` / ``new_counts`` 可以是
    ``{"searches": 1601, "returns": 1}`` 这样的映射，也可以是
    ``(searches, returns)`` 二元组。
    """
    old_searches, old_returns = parse_counts(old_counts, "old")
    new_searches, new_returns = parse_counts(new_counts, "new")
    old_rate = Fraction(old_returns, old_searches)
    new_rate = Fraction(new_returns, new_searches)
    delta = new_rate - old_rate

    if delta > 0:
        direction, decision, target = UP, REVIEW_NEW, NEW
    elif delta < 0:
        direction, decision, target = DOWN, REVIEW_OLD, OLD
    else:
        # 确实持平：按交班规则名额留给旧版，变化值报整数 0。
        direction, decision, target = FLAT, REVIEW_OLD, OLD

    relative = None if old_rate == 0 else delta / old_rate
    return {
        "old": rate_block(OLD, old_searches, old_returns, old_rate),
        "new": rate_block(NEW, new_searches, new_returns, new_rate),
        # 唯一签署的变化值：新版占比减旧版占比。持平时为 int 0。
        "change": 0 if delta == 0 else float(delta),
        "change_exact": exact_fraction(delta.numerator, delta.denominator),
        "direction": direction,
        "direction_label": DIRECTION_LABELS[direction],
        "decision": decision,
        "review_target": target,
        "decision_label": DECISION_LABELS[decision],
        "rule": RULE_TEXT,
        "relative_change": None if relative is None else float(relative),
        "relative_change_exact": None if relative is None
        else exact_fraction(relative.numerator, relative.denominator),
    }


# 便于不同调用方按直觉命名导入
change_from_counts = evaluate
compute_change = evaluate
change_value = evaluate
rate_change = evaluate


def rate_difference(old_returns, old_searches, new_returns, new_searches):
    """显式参数版：返回 ``evaluate`` 的变化字段子集。"""
    result = evaluate({"searches": old_searches, "returns": old_returns},
                      {"searches": new_searches, "returns": new_returns})
    return {key: result[key] for key in (
        "change", "change_exact", "direction", "direction_label",
        "decision", "review_target", "relative_change")}


def current_stats(db):
    search_rows = {row[0]: row[1] for row in db.execute(
        "SELECT version, COUNT(*) FROM handover_retrievals GROUP BY version")}
    receipt_rows = {row[0]: row[1] for row in db.execute(
        "SELECT version, COUNT(*) FROM handover_receipts GROUP BY version")}
    return {
        OLD: {"searches": int(search_rows.get(OLD, 0)),
              "returns": int(receipt_rows.get(OLD, 0))},
        NEW: {"searches": int(search_rows.get(NEW, 0)),
              "returns": int(receipt_rows.get(NEW, 0))},
    }


def receipt_id_groups(db):
    groups = {OLD: [], NEW: []}
    for row in db.execute(
            "SELECT version, receipt_id FROM handover_receipts ORDER BY rowid"):
        groups.setdefault(row[0], []).append(row[1])
    return groups


def stats_snapshot(db):
    evaluation = evaluate(current_stats(db)[OLD], current_stats(db)[NEW])
    return {"basis": "records", **evaluation, "receipt_ids": receipt_id_groups(db)}


def record_retrievals(db, actor_name, payload):
    """批量登记“给出了指引”的检索记录（分母）。按检索号幂等。"""
    body = object_value(payload, "retrieval batch")
    events = body.get("events")
    if events is None:
        events = body.get("retrievals")
    if not isinstance(events, list) or not 1 <= len(events) <= 10000:
        raise BusinessError("Supply between 1 and 10000 retrieval events")
    accepted = duplicates = 0
    for item in events:
        event = object_value(item, "retrieval event")
        retrieval_id = text(event.get("id") or event.get("retrieval_id") or event.get("search_id"),
                            "retrieval id", 80)
        version = normalize_version(event.get("version") or event.get("edition"), "version")
        district = optional_text(event.get("district") or event.get("area"), "district", 80)
        cursor = db.execute(
            "INSERT OR IGNORE INTO handover_retrievals(id,version,district,actor) "
            "VALUES (?,?,?,?)",
            (retrieval_id, version, district, actor_name))
        if cursor.rowcount == 1:
            accepted += 1
        else:
            duplicates += 1
    return {"accepted": accepted, "duplicates": duplicates, "stats": current_stats(db)}


def record_receipt(db, actor_name, payload):
    """登记一笔退回回执；同一回执编号重送只计一次。

    也接受 ``{"receipts": [...]}`` 批量形状。
    """
    body = object_value(payload, "receipt")
    batch = body.get("receipts")
    if isinstance(batch, list):
        items = [record_receipt(db, actor_name, item) for item in batch]
        recorded = sum(1 for item in items if item["recorded"])
        return {"recorded": True, "accepted": recorded, "receipts": items}

    receipt_id = text(body.get("receipt_id") or body.get("id"), "receipt_id", 80)
    version = normalize_version(body.get("version") or body.get("edition")
                                or body.get("target_version"), "version")
    retrieval_id = optional_text(body.get("search_id") or body.get("retrieval_id")
                                 or body.get("search_ref"), "retrieval_id", 80)
    district = optional_text(body.get("district") or body.get("area") or body.get("zone"),
                             "district", 80)
    note = optional_text(body.get("note") or body.get("memo"), "note", 300)

    saved = db.execute("SELECT version FROM handover_receipts WHERE receipt_id=?",
                       (receipt_id,)).fetchone()
    if saved is not None:
        if saved[0] != version:
            raise Conflict("Receipt id was already recorded for a different version")
        return {"receipt_id": receipt_id, "version": version, "recorded": False}

    db.execute(
        "INSERT INTO handover_receipts(receipt_id,version,retrieval_id,district,actor,note) "
        "VALUES (?,?,?,?,?,?)",
        (receipt_id, version, retrieval_id, district, actor_name, note))
    return {"receipt_id": receipt_id, "version": version, "recorded": True}


def list_receipts(db, version=None, limit=200):
    if version is not None:
        version = normalize_version(version, "version filter")
    limit = integer(limit, "limit", 1, 1000)
    if version is None:
        rows = db.execute(
            "SELECT receipt_id,version,retrieval_id,district,actor,note,created "
            "FROM handover_receipts ORDER BY rowid DESC LIMIT ?", (limit,))
    else:
        rows = db.execute(
            "SELECT receipt_id,version,retrieval_id,district,actor,note,created "
            "FROM handover_receipts WHERE version=? ORDER BY rowid DESC LIMIT ?",
            (version, limit))
    return [dict(row) for row in rows]


def _explicit_counts(body):
    explicit = body.get("versions") or body.get("counts") or body.get("metrics")
    if explicit is None and any(key in body for key in
                                ("old_searches", "old_returns", "new_searches", "new_returns")):
        explicit = {
            OLD: {"searches": body.get("old_searches"), "returns": body.get("old_returns")},
            NEW: {"searches": body.get("new_searches"), "returns": body.get("new_returns")},
        }
    if explicit is None:
        return None
    if not isinstance(explicit, dict):
        raise BusinessError("versions/counts must be an object")
    old_counts = explicit.get(OLD, explicit.get("old"))
    new_counts = explicit.get(NEW, explicit.get("new"))
    if old_counts is None or new_counts is None:
        raise BusinessError("Sheet counts must contain both old and new versions")
    return old_counts, new_counts


def open_sheet(db, actor_name, payload, retry_key=None):
    """按当前回执与检索记录（或单内显式计数）签出一张交班单快照。

    经过服务层幂等重试时 ``retry_key`` 就是现有请求的重试编号；直接调用
    本函数而不提供编号时生成一个一次性单号。
    """
    body = object_value(payload, "handover sheet request")
    if retry_key is None:
        key = uuid4().hex
    else:
        key = text(retry_key, "idempotency key", 96)
    district = optional_text(body.get("district") or body.get("area") or body.get("zone"),
                             "district", 80)

    explicit = _explicit_counts(body)
    if explicit is not None:
        evaluation = evaluate(explicit[0], explicit[1])
        basis = "request-counts"
        receipt_ids = {"old": [], "new": []}
    else:
        evaluation = evaluate(current_stats(db)[OLD], current_stats(db)[NEW])
        basis = "records"
        receipt_ids = receipt_id_groups(db)

    sheet_id = uuid4().hex
    signed_at = db.execute("SELECT CURRENT_TIMESTAMP AS ts").fetchone()["ts"]
    sheet = {
        "sheet_id": sheet_id,
        "kind": "handover_sheet",
        "schema_version": 1,
        "signed_at": signed_at,
        "actor": actor_name,
        "district": district,
        "retry_key": key,
        "basis": basis,
        "versions": {OLD: evaluation[OLD], NEW: evaluation[NEW]},
        "receipt_ids": receipt_ids,
        # 唯一签署的变化值及其可复核的精确分数
        "change": evaluation["change"],
        "change_exact": evaluation["change_exact"],
        # 同一数值的常用别名，方便不同调用方读取
        "delta": evaluation["change"],
        "change_value": evaluation["change"],
        "rate_change": evaluation["change"],
        "direction": evaluation["direction"],
        "trend": evaluation["direction"],
        "direction_label": evaluation["direction_label"],
        "decision": evaluation["decision"],
        "review_target": evaluation["review_target"],
        "target_version": evaluation["review_target"],
        "decision_label": evaluation["decision_label"],
        "rule": RULE_TEXT,
        "relative_change": evaluation["relative_change"],
        "relative_change_exact": evaluation["relative_change_exact"],
    }
    db.execute(
        "INSERT INTO handover_sheets(sheet_id,actor,retry_key,district,snapshot) "
        "VALUES (?,?,?,?,?)",
        (sheet_id, actor_name, key, district, dump(sheet)))
    return sheet


def get_sheet(db, sheet_id=None, key=None, actor=None):
    if sheet_id:
        row = db.execute("SELECT snapshot FROM handover_sheets WHERE sheet_id=?",
                         (text(sheet_id, "sheet_id", 64),)).fetchone()
    elif key:
        key = text(key, "retry key", 96)
        if actor:
            row = db.execute(
                "SELECT snapshot FROM handover_sheets WHERE retry_key=? AND actor=?",
                (key, actor)).fetchone()
        else:
            row = db.execute("SELECT snapshot FROM handover_sheets WHERE retry_key=?",
                             (key,)).fetchone()
    else:
        raise BusinessError("Provide sheet_id or retry key")
    if row is None:
        raise Missing("Handover sheet does not exist")
    return load(row["snapshot"])


def list_sheets(db, actor=None, limit=100):
    limit = integer(limit, "limit", 1, 500)
    if actor:
        rows = db.execute(
            "SELECT snapshot FROM handover_sheets WHERE actor=? ORDER BY rowid DESC LIMIT ?",
            (actor, limit))
    else:
        rows = db.execute(
            "SELECT snapshot FROM handover_sheets ORDER BY rowid DESC LIMIT ?", (limit,))
    sheets = [load(row["snapshot"]) for row in rows]
    return [{
        "sheet_id": sheet["sheet_id"],
        "signed_at": sheet["signed_at"],
        "actor": sheet["actor"],
        "district": sheet.get("district", ""),
        "retry_key": sheet["retry_key"],
        "change": sheet["change"],
        "change_exact": sheet["change_exact"],
        "direction": sheet["direction"],
        "decision": sheet["decision"],
        "review_target": sheet["review_target"],
    } for sheet in sheets]


def seed_story(db, actor="morning-signoff"):
    """写入换版当天早班签字时的基线：旧版 1601 检索/1 退回，新版 1600/1。"""
    retrievals = (
        [(f"OLD-SEARCH-{i:04d}", OLD, "switch-day", actor)
         for i in range(1, STORY_OLD_SEARCHES + 1)]
        + [(f"NEW-SEARCH-{i:04d}", NEW, "switch-day", actor)
           for i in range(1, STORY_NEW_SEARCHES + 1)]
    )
    db.executemany(
        "INSERT OR IGNORE INTO handover_retrievals(id,version,district,actor) VALUES (?,?,?,?)",
        retrievals)
    receipts = [
        (STORY_OLD_SIGN_RECEIPT, OLD, "OLD-SEARCH-0001", "switch-day", actor,
         "早班签字时旧版 1601 次指引中的唯一退回"),
        (STORY_NEW_SIGN_RECEIPT, NEW, "NEW-SEARCH-0001", "switch-day", actor,
         "早班签字时新版 1600 次指引中的唯一退回"),
    ]
    db.executemany(
        "INSERT OR IGNORE INTO handover_receipts(receipt_id,version,retrieval_id,"
        "district,actor,note) VALUES (?,?,?,?,?,?)", receipts)
    return stats_snapshot(db)


# 模块级入口别名，便于不同调用方按各自命名习惯接入。
create_sheet = open_sheet
create_handover_sheet = open_sheet
sign_sheet = open_sheet
add_receipt = record_receipt
submit_receipt = record_receipt
ingest_receipt = record_receipt
add_retrievals = record_retrievals
ingest_retrievals = record_retrievals
list_receipt = list_receipts
fetch_sheet = get_sheet
