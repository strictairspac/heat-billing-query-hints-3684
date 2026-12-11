from app import deltas, feedback, handover, inventory, journal, observability, policies, release_checks, releases
from app.access import Actor
from app.db import Store
from app.domain.contracts import COMMANDS, DEMOS, OTHER_POLICY, POLICY, PROFILE, RECORDS
from app.errors import BusinessError
from app.jsoncodec import integer, object_value
import platform
from app.mutations import operate
from app.search import live_search


class CatalogService:
    def __init__(self, database):
        self.store = Store(database)
        self.store.initialize()

    def seed(self):
        with self.store.transaction(write=True) as db:
            current = releases.active(db)
            if current is not None:
                return {"created": False, **current}
            inventory.ingest(db, [{"id": row["id"], "sequence": 1, "record": row} for row in RECORDS])
            revision = policies.stage(db, POLICY, "seed")["revision"]
            alternate = policies.stage(db, OTHER_POLICY, "seed")["revision"]
            release = releases.publish(db, revision, 0, "seed", "seed")
            journal.append(db, "seed", "seed", release["generation"], {"alternate_revision": alternate})
            return {"created": True, **release}

    def profile(self):
        return {**PROFILE, "operations": COMMANDS, "sample_queries": [item[0] for item in DEMOS]}

    def status(self):
        mode = self.store.check()
        with self.store.transaction() as db:
            release = releases.active(db)
        return {"status": "ok", "python": platform.python_version(), "journal_mode": mode, "generation": release["generation"] if release else 0}

    def info(self, actor):
        actor.require("preview")
        with self.store.transaction() as db:
            return {"current": releases.active(db), "policies": policies.inventory(db),
                    "releases": releases.all_releases(db), "input_high_water": inventory.change_number(db)}

    def search(self, actor, query, observe=False):
        actor.require("search")
        if type(observe) is not bool:
            raise BusinessError("observe must be boolean")
        with self.store.transaction(write=observe) as db:
            result = live_search(db, query, actor)
            if observe:
                result["impression_id"] = feedback.expose(db, actor.name, result["generation"], result)
            return result

    def preview(self, actor, payload):
        actor.require("preview")
        with self.store.transaction() as db:
            return release_checks.preview(db, actor, payload)

    def deltas(self, actor, after=0, ceiling=None, limit=25):
        actor.require("preview")
        with self.store.transaction() as db:
            return deltas.changes_page(db, after, ceiling, limit)

    def events(self, actor, after=0):
        actor.require("audit")
        with self.store.transaction() as db:
            return journal.recent(db, after)

    def measurements(self, actor, generation):
        actor.require("audit")
        with self.store.transaction() as db:
            return observability.measurements(db, generation)

    def add_feedback(self, actor, payload):
        actor.require("feedback")
        with self.store.transaction(write=True) as db:
            return feedback.record(db, actor.name, payload)

    # ---- 夜班交班单 -------------------------------------------------

    def handover_stats(self, actor):
        actor.require("handover")
        with self.store.transaction() as db:
            return handover.stats_snapshot(db)

    #: 交班查询的常用别名
    handover_query = handover_stats
    query_handover = handover_stats

    def record_handover_retrievals(self, actor, payload):
        actor.require("handover")
        body = object_value(payload)
        with self.store.transaction(write=True) as db:
            result = handover.record_retrievals(db, actor.name, body)
            journal.append(db, actor.name, "handover_retrievals", None,
                            {"accepted": result["accepted"], "duplicates": result["duplicates"]})
            return result

    ingest_handover_retrievals = record_handover_retrievals

    def record_handover_receipt(self, actor, payload):
        actor.require("handover")
        body = object_value(payload)
        with self.store.transaction(write=True) as db:
            result = handover.record_receipt(db, actor.name, body)
            if result.get("recorded") and "receipt_id" in result:
                journal.append(db, actor.name, "handover_receipt", None,
                               {"receipt_id": result["receipt_id"], "version": result["version"]})
            return result

    add_handover_receipt = record_handover_receipt
    submit_handover_receipt = record_handover_receipt
    ingest_handover_receipt = record_handover_receipt
    handover_receipt = record_handover_receipt

    def handover_receipts(self, actor, version=None, limit=200):
        actor.require("handover")
        with self.store.transaction() as db:
            return {"receipts": handover.list_receipts(db, version, limit)}

    list_handover_receipts = handover_receipts

    def create_handover_sheet(self, actor, payload, key):
        """签出交班单；沿用现有请求的重试编号（Idempotency-Key）。

        同账号同键同内容的重试由 ``journal.once`` 直接读回签出时的整张
        单快照；换键才会按最新回执重新计算。
        """
        actor.require("handover")
        body = object_value(payload)
        with self.store.transaction(write=True) as db:
            def apply():
                sheet = handover.open_sheet(db, actor.name, body, key)
                journal.append(db, actor.name, "handover_sheet", None,
                               {"sheet_id": sheet["sheet_id"], "retry_key": key,
                                "change": sheet["change"], "direction": sheet["direction"],
                                "decision": sheet["decision"]})
                return sheet
            return journal.once(db, actor.name, key, "handover_sheet", body, apply)

    open_handover_sheet = create_handover_sheet
    handover_sheet = create_handover_sheet
    sign_handover_sheet = create_handover_sheet

    def handover_sheets(self, actor, sheet_id=None, key=None, limit=100):
        actor.require("handover")
        with self.store.transaction() as db:
            if sheet_id or key:
                return handover.get_sheet(db, sheet_id=sheet_id, key=key, actor=actor.name)
            return {"sheets": handover.list_sheets(db, actor.name, limit)}

    list_handover_sheets = handover_sheets
    get_handover_sheet = handover_sheets

    def handover_seed(self, actor):
        actor.require("handover")
        with self.store.transaction(write=True) as db:
            stats = handover.seed_story(db, actor.name)
            journal.append(db, actor.name, "handover_seed", None,
                           {"old_searches": handover.STORY_OLD_SEARCHES,
                            "new_searches": handover.STORY_NEW_SEARCHES})
            return {"seeded": True, "stats": stats}

    def handover_story(self, actor):
        """按题面时间线完整演练：签字单 → 旧版补回 → 同号重试 → 新版迟到 → 换号新单。"""
        actor.require("handover")
        self.handover_seed(actor)
        signoff_payload = {"district": "switch-day-signoff"}
        s0 = self.create_handover_sheet(actor, signoff_payload, "story-signoff-key")

        old_supplement = self.record_handover_receipt(actor, {
            "receipt_id": handover.STORY_OLD_SUPPLEMENT, "version": handover.OLD,
            "search_id": "OLD-SEARCH-1601", "district": "night-shift",
            "note": "旧版另一笔检索的退回回执"})
        old_receipts = self.handover_receipts(actor, handover.OLD, 1000)["receipts"]
        s1 = self.create_handover_sheet(
            actor, {"district": "night-shift-new-sheet"}, "story-night-new-key")

        # 回传途中断线：同号、同内容重试，必须读回签出时的 S0 整张快照。
        s0_retry = self.create_handover_sheet(actor, dict(signoff_payload), "story-signoff-key")

        new_late = self.record_handover_receipt(actor, {
            "receipt_id": handover.STORY_NEW_LATE, "version": handover.NEW,
            "search_id": "NEW-SEARCH-1600", "district": "night-shift",
            "note": "新版迟到的一笔退回记录"})
        new_late_duplicate = self.record_handover_receipt(actor, {
            "receipt_id": handover.STORY_NEW_LATE, "version": handover.NEW,
            "search_id": "NEW-SEARCH-1600", "district": "night-shift",
            "note": "新版迟到的一笔退回记录"})
        s2 = self.create_handover_sheet(
            actor, {"district": "new-key-after-late"}, "story-after-new-late-key")

        expected_s0 = 1 / 2_561_600
        expected_s1 = -1599 / 2_561_600
        expected_s2 = 1 / 1_280_800

        def relerr(actual, expected):
            return abs(actual - expected) / abs(expected) if expected else 0.0

        new_receipt_rows = self.handover_receipts(actor, handover.NEW, 1000)["receipts"]
        new_receipt_ids = [item["receipt_id"] for item in new_receipt_rows]
        checks = {
            "signoff_change_exact": s0["change_exact"] == {"numerator": 1, "denominator": 2561600},
            "signoff_change_within_tolerance": relerr(s0["change"], expected_s0) <= 1e-6,
            "signoff_direction_up_review_new": (s0["direction"] == "up"
                                                and s0["decision"] == "review_new"),
            "same_key_retry_returns_signed_snapshot": s0_retry == s0,
            "retry_keeps_signoff_counts": (
                s0_retry["versions"]["old"]["searches"] == 1601
                and s0_retry["versions"]["old"]["returns"] == 1
                and s0_retry["versions"]["new"]["searches"] == 1600
                and s0_retry["versions"]["new"]["returns"] == 1),
            "old_supplement_queryable": any(
                item["receipt_id"] == handover.STORY_OLD_SUPPLEMENT
                for item in old_receipts),
            "night_sheet_uses_old_supplement": (
                s1["versions"]["old"]["returns"] == 2
                and s1["change_exact"] == {"numerator": -1599, "denominator": 2561600}
                and relerr(s1["change"], expected_s1) <= 1e-6
                and s1["direction"] == "down" and s1["decision"] == "review_old"),
            "late_new_receipt_present": handover.STORY_NEW_LATE in new_receipt_ids,
            "duplicate_receipt_counts_once": (
                new_late_duplicate["recorded"] is False
                and len(new_receipt_ids) == 2
                and new_receipt_ids.count(handover.STORY_NEW_LATE) == 1),
            "new_key_sheet_sees_late_new_return": (
                s2["versions"]["new"]["returns"] == 2
                and s2["change_exact"] == {"numerator": 1, "denominator": 1280800}
                and relerr(s2["change"], expected_s2) <= 1e-6
                and s2["direction"] == "up" and s2["decision"] == "review_new"),
        }
        return {"passed": all(checks.values()), "checks": checks,
                "signoff_sheet": s0, "signoff_retry": s0_retry,
                "old_supplement": old_supplement, "old_receipts": old_receipts,
                "night_sheet": s1, "new_late_receipt": new_late,
                "new_late_replay": new_late_duplicate, "later_sheet": s2}

    def edit(self, actor, action, body, key):
        handover_actions = {
            "handover", "handover_sheet", "handover-sheet", "open_handover_sheet",
            "handover_receipt", "handover-receipt",
            "handover_retrievals", "handover-retrievals",
        }
        if action in {"publish", "rollback"}:
            actor.require("publish")
        elif action == "operate":
            actor.require("workflow")
        elif action in handover_actions:
            actor.require("handover")
        else:
            actor.require("edit")
        body = object_value(body)
        with self.store.transaction(write=True) as db:
            def apply():
                if action == "ingest":
                    output = inventory.ingest(db, body.get("events"))
                elif action == "stage":
                    output = policies.stage(db, body.get("policy"), actor.name)
                elif action == "publish":
                    output = release_checks.publish(db, actor, body)
                elif action == "rollback":
                    current = releases.require_generation(db, body.get("expected_generation"))
                    if current is None:
                        raise BusinessError("No publication to roll back")
                    output = releases.publish(db, current["revision"], current["generation"], actor.name,
                                              "rollback", integer(body.get("target_generation"), "target_generation", 1))
                elif action == "operate":
                    output = operate(db, actor, body.get("command"), body.get("payload", {}),
                                     body.get("expected_generation"))
                elif action in {"handover", "handover_sheet", "handover-sheet",
                                "open_handover_sheet"}:
                    output = handover.open_sheet(db, actor.name, body, key)
                elif action in {"handover_receipt", "handover-receipt"}:
                    output = handover.record_receipt(db, actor.name, body)
                elif action in {"handover_retrievals", "handover-retrievals"}:
                    output = handover.record_retrievals(db, actor.name, body)
                else:
                    raise BusinessError("Unknown change operation")
                current = releases.active(db)
                journal.append(db, actor.name, action, current["generation"] if current else None,
                               {"result": {name: item for name, item in output.items() if name != "response"}})
                return output
            return journal.once(db, actor.name, key, action, body, apply)

    def demo(self):
        self.seed()
        actor = Actor("demo-viewer", "viewer")
        examples = []
        for query, expected in DEMOS:
            result = self.search(actor, query)
            actual = result["items"][0]["id"] if result["items"] else None
            examples.append({"query": query, "expected": expected, "actual": actual,
                             "pass": actual == expected, "generation": result["generation"]})
        return {"project": PROFILE["title"], "examples": examples,
                "passed": sum(example["pass"] for example in examples)}
