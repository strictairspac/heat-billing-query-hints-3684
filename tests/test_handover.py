"""夜班交班单验收测试：变化值精度、方向、快照重试、补回回执、并发开单与性能。

这些用例把题面的时间线固化为可执行规格：

* 签字时旧版 1601 检索/1 退回，新版 1600/1，正确变化值为
  ``1/1600 - 1/1601 = 1/2561600``（上升 -> 查新版），不得再报持平。
* 旧版补回一笔后，夜班新单按 1601/2 对 1600/1 计算，变化为
  ``-1599/2561600``（下降 -> 名额留给旧版），且旧版查询能查到补回回执。
* 已签出单同号重试读回签出时整张快照；换号新单才能看到新版迟到退回；
  同一张回执重送只计一次。
* 四个片区并发各开六张，第 95 百分位开单用时不超过 60 毫秒。
"""

import http.client
import json
import math
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Thread

from app import handover
from app.access import Actor
from app.http_api import create_server
from app.service import CatalogService
from tests.support import CatalogCase, EDITOR, PUBLISHER, VIEWER

EXPECTED_S0 = 1 / 2_561_600          # 1/1600 - 1/1601
EXPECTED_S1 = -1599 / 2_561_600      # 1/1600 - 2/1601
EXPECTED_S2 = 1 / 1_280_800          # 2/1600 - 2/1601
TOLERANCE = 1e-6


def relative_error(actual, expected):
    if expected == 0:
        return abs(actual)
    return abs(actual - expected) / abs(expected)


def percentile_linear(values, percent):
    ordered = sorted(values)
    position = percent / 100 * (len(ordered) - 1)
    low = int(math.floor(position))
    fraction = position - low
    if low + 1 < len(ordered):
        return ordered[low] + (ordered[low + 1] - ordered[low]) * fraction
    return ordered[low]


class HandoverMathTests(CatalogCase):
    def test_signoff_difference_is_exact_nonzero_and_positive(self):
        result = handover.evaluate(
            {"searches": 1601, "returns": 1},
            {"searches": 1600, "returns": 1})
        self.assertEqual(result["change_exact"],
                         {"numerator": 1, "denominator": 2561600})
        self.assertAlmostEqual(result["change"], EXPECTED_S0, delta=EXPECTED_S0 * 1e-12)
        self.assertLessEqual(relative_error(result["change"], EXPECTED_S0), TOLERANCE)
        self.assertEqual(result["direction"], handover.UP)
        self.assertEqual(result["direction_label"], "上升")
        self.assertEqual(result["decision"], handover.REVIEW_NEW)
        self.assertEqual(result["review_target"], "new")
        self.assertGreater(result["new"]["return_rate"], result["old"]["return_rate"])

    def test_six_decimal_rounding_is_what_made_it_look_flat(self):
        # 旧交班查询把占比保留六位小数：两个不同占比都变成 0.000625。
        self.assertEqual(round(1 / 1601, 6), round(1 / 1600, 6))
        self.assertEqual(round(1 / 1601, 6), 0.000625)
        # 精确差值不被舍入吞掉。
        self.assertNotEqual(
            handover.rate_difference(1, 1601, 1, 1600)["change"], 0)

    def test_true_equality_reports_zero_and_keeps_slot_for_old(self):
        result = handover.evaluate(
            {"searches": 1601, "returns": 1},
            {"searches": 3202, "returns": 2})  # 同为 1/1601
        self.assertEqual(result["change"], 0)
        self.assertIsInstance(result["change"], int)
        self.assertEqual(result["change_exact"], {"numerator": 0, "denominator": 1})
        self.assertEqual(result["direction"], handover.FLAT)
        self.assertEqual(result["decision"], handover.REVIEW_OLD)
        self.assertEqual(result["review_target"], "old")
        # 二元组与别名入口等价。
        again = handover.compute_change((1601, 1), (3202, 2))
        self.assertEqual(again["change"], 0)

    def test_old_supplement_flips_direction_to_down(self):
        result = handover.evaluate(
            {"searches": 1601, "returns": 2},
            {"searches": 1600, "returns": 1})
        self.assertEqual(result["change_exact"],
                         {"numerator": -1599, "denominator": 2561600})
        self.assertLessEqual(relative_error(result["change"], EXPECTED_S1), TOLERANCE)
        self.assertEqual(result["direction"], handover.DOWN)
        self.assertEqual(result["decision"], handover.REVIEW_OLD)

    def test_late_new_return_after_old_supplement_is_up_again(self):
        result = handover.evaluate(
            {"searches": 1601, "returns": 2},
            {"searches": 1600, "returns": 2})
        self.assertEqual(result["change_exact"],
                         {"numerator": 1, "denominator": 1280800})
        self.assertLessEqual(relative_error(result["change"], EXPECTED_S2), TOLERANCE)
        self.assertEqual(result["direction"], handover.UP)
        self.assertEqual(result["decision"], handover.REVIEW_NEW)

    def test_version_aliases_and_validation(self):
        self.assertEqual(handover.normalize_version("旧版"), handover.OLD)
        self.assertEqual(handover.normalize_version("NEW"), handover.NEW)
        self.assertEqual(handover.normalize_version("v1"), handover.OLD)
        self.assertEqual(handover.normalize_version("新版"), handover.NEW)
        with self.assertRaises(Exception):
            handover.normalize_version("mars")
        with self.assertRaises(Exception):
            handover.evaluate({"searches": 0, "returns": 0},
                             {"searches": 10, "returns": 1})
        with self.assertRaises(Exception):
            handover.evaluate({"searches": 10, "returns": 11},
                             {"searches": 10, "returns": 1})


class HandoverStoryTests(CatalogCase):
    def seed_signoff(self):
        self.catalog.handover_seed(PUBLISHER)

    def open(self, key, payload=None, actor=VIEWER):
        return self.catalog.create_handover_sheet(
            actor, payload or {"district": "测试片区"}, key)

    def test_signoff_sheet_reports_corrected_change_and_decision(self):
        self.seed_signoff()
        sheet = self.open("signoff-key", {"district": "早班签字"})
        self.assertEqual(sheet["versions"]["old"]["searches"], 1601)
        self.assertEqual(sheet["versions"]["old"]["returns"], 1)
        self.assertEqual(sheet["versions"]["new"]["searches"], 1600)
        self.assertEqual(sheet["versions"]["new"]["returns"], 1)
        self.assertEqual(sheet["change_exact"],
                         {"numerator": 1, "denominator": 2561600})
        self.assertLessEqual(relative_error(sheet["change"], EXPECTED_S0), TOLERANCE)
        self.assertEqual(sheet["direction"], "up")
        self.assertEqual(sheet["decision"], "review_new")
        # 单上列出的计数必须能解释变化值。
        explained = (
            sheet["versions"]["new"]["returns"] / sheet["versions"]["new"]["searches"]
            - sheet["versions"]["old"]["returns"] / sheet["versions"]["old"]["searches"])
        self.assertLessEqual(relative_error(sheet["change"], explained), TOLERANCE)

    def test_old_supplement_is_queryable_and_night_sheet_routes_to_old(self):
        self.seed_signoff()
        supplement = self.catalog.record_handover_receipt(VIEWER, {
            "receipt_id": handover.STORY_OLD_SUPPLEMENT, "version": "old",
            "search_id": "OLD-SEARCH-1601", "note": "旧版另一笔检索的退回回执"})
        self.assertTrue(supplement["recorded"])

        old_rows = self.catalog.handover_receipts(VIEWER, "old", 1000)["receipts"]
        self.assertIn(handover.STORY_OLD_SUPPLEMENT,
                      [row["receipt_id"] for row in old_rows])
        # 单查旧版即可见到补回的那一笔。
        only_old = self.catalog.handover_receipts(VIEWER, "旧版")["receipts"]
        self.assertTrue(any(row["receipt_id"] == handover.STORY_OLD_SUPPLEMENT
                            for row in only_old))

        night = self.open("night-new-key", {"district": "夜班新单"})
        self.assertEqual(night["versions"]["old"]["searches"], 1601)
        self.assertEqual(night["versions"]["old"]["returns"], 2)
        self.assertEqual(night["versions"]["new"]["searches"], 1600)
        self.assertEqual(night["versions"]["new"]["returns"], 1)
        self.assertEqual(night["change_exact"],
                         {"numerator": -1599, "denominator": 2561600})
        self.assertLessEqual(relative_error(night["change"], EXPECTED_S1), TOLERANCE)
        self.assertEqual(night["direction"], "down")
        self.assertEqual(night["decision"], "review_old")

    def test_same_key_retry_reads_signed_snapshot_even_after_late_returns(self):
        self.seed_signoff()
        payload = {"district": "已签出单"}
        signed = self.open("lost-return-key", payload)

        # 夜班新单先纳入旧版补回。
        self.catalog.record_handover_receipt(VIEWER, {
            "receipt_id": handover.STORY_OLD_SUPPLEMENT, "version": "old"})
        self.open("night-key", {"district": "夜班单"})
        # 随后新版又有一笔迟到退回。
        self.catalog.record_handover_receipt(VIEWER, {
            "receipt_id": handover.STORY_NEW_LATE, "version": "new"})

        # 回传断线后同号、同内容重试：读回签出时的整张交班单。
        retry = self.open("lost-return-key", dict(payload))
        self.assertEqual(retry["sheet_id"], signed["sheet_id"])
        self.assertEqual(retry, signed)
        self.assertEqual(retry["versions"]["old"]["returns"], 1)
        self.assertEqual(retry["versions"]["new"]["returns"], 1)
        self.assertEqual(retry["change_exact"],
                         {"numerator": 1, "denominator": 2561600})

        # 按单号/重试号也能读回同一张快照。
        by_id = self.catalog.handover_sheets(VIEWER, sheet_id=signed["sheet_id"])
        self.assertEqual(by_id, signed)
        by_key = self.catalog.handover_sheets(VIEWER, key="lost-return-key")
        self.assertEqual(by_key["sheet_id"], signed["sheet_id"])

        # 换号开出的新单看到新版刚补回的退回（旧版补回也在）。
        fresh = self.open("new-key-after-late", {"district": "换号新单"})
        self.assertEqual(fresh["versions"]["old"]["returns"], 2)
        self.assertEqual(fresh["versions"]["new"]["returns"], 2)
        self.assertEqual(fresh["change_exact"],
                         {"numerator": 1, "denominator": 1280800})
        self.assertEqual(fresh["direction"], "up")
        self.assertEqual(fresh["decision"], "review_new")

    def test_same_receipt_resend_counts_once(self):
        self.seed_signoff()
        first = self.catalog.record_handover_receipt(VIEWER, {
            "receipt_id": "DUP-RECEIPT-1", "version": "new"})
        second = self.catalog.record_handover_receipt(VIEWER, {
            "receipt_id": "DUP-RECEIPT-1", "version": "new"})
        self.assertTrue(first["recorded"])
        self.assertFalse(second["recorded"])
        new_rows = self.catalog.handover_receipts(VIEWER, "new", 1000)["receipts"]
        self.assertEqual(sum(row["receipt_id"] == "DUP-RECEIPT-1" for row in new_rows), 1)
        stats = self.catalog.handover_stats(VIEWER)
        # 签字基线新版 1 笔 + 重送回执 1 笔（仅计一次）= 2。
        self.assertEqual(stats["new"]["returns"], 2)

    def test_retry_key_cannot_bind_different_content(self):
        self.seed_signoff()
        self.open("shared-key", {"district": "A"})
        from app.errors import Conflict
        with self.assertRaises(Conflict):
            self.open("shared-key", {"district": "B"})

    def test_missing_retry_key_is_rejected(self):
        self.seed_signoff()
        from app.errors import BusinessError
        with self.assertRaises(BusinessError):
            self.catalog.create_handover_sheet(VIEWER, {"district": "无号"}, None)

    def test_generic_edit_path_supports_handover_command(self):
        self.seed_signoff()
        sheet = self.catalog.edit(
            VIEWER, "handover", {"district": "通用路由"}, "generic-handover-key")
        self.assertEqual(sheet["direction"], "up")
        replay = self.catalog.edit(
            VIEWER, "handover", {"district": "通用路由"}, "generic-handover-key")
        self.assertEqual(replay, sheet)
        receipts = self.catalog.edit(
            VIEWER, "handover_receipt",
            {"receipt_id": "GEN-REC-1", "version": "old"}, "generic-receipt-key")
        self.assertTrue(receipts["recorded"])

    def test_snapshot_and_receipts_survive_reopening_database(self):
        self.seed_signoff()
        signed = self.open("persist-key", {"district": "持久化片区"})
        self.catalog.record_handover_receipt(VIEWER, {
            "receipt_id": handover.STORY_OLD_SUPPLEMENT, "version": "old"})
        reopened = CatalogService(self.database)
        reread = reopened.handover_sheets(VIEWER, key="persist-key")
        self.assertEqual(reread, signed)
        rows = reopened.handover_receipts(VIEWER, "old")["receipts"]
        self.assertIn(handover.STORY_OLD_SUPPLEMENT,
                      [row["receipt_id"] for row in rows])

    def test_viewer_role_has_handover_permission(self):
        # tests.support.VIEWER 是 viewer 角色；夜班开单与回执登记都应放行。
        self.seed_signoff()
        sheet = self.catalog.create_handover_sheet(
            VIEWER, {"district": "viewer 开单"}, "viewer-key")
        self.assertEqual(sheet["kind"], "handover_sheet")
        self.assertEqual(sheet["actor"], VIEWER.name)
        self.catalog.record_handover_receipt(VIEWER, {
            "receipt_id": "VIEWER-REC", "version": "new"})


class HandoverConcurrencyTests(CatalogCase):
    def seed_volumes(self):
        self.catalog.handover_seed(PUBLISHER)

    def test_four_districts_six_sheets_each_p95_under_60ms(self):
        self.seed_volumes()
        # 预热一次，避免首批连接/WAL 初始化计入百分位。
        warm = self.catalog.create_handover_sheet(
            PUBLISHER, {"district": "warmup"}, "warmup-key")
        self.assertEqual(warm["change_exact"],
                         {"numerator": 1, "denominator": 2561600})

        latencies = []
        sheets = []
        gate = Barrier(4)

        def open_district(district_index):
            gate.wait(timeout=5)
            district = f"片区{['一', '二', '三', '四'][district_index]}"
            for j in range(6):
                key = f"district-{district_index}-sheet-{j}"
                started = time.perf_counter()
                sheet = self.catalog.create_handover_sheet(
                    PUBLISHER, {"district": district}, key)
                latencies.append((time.perf_counter() - started) * 1000)
                sheets.append(sheet)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(open_district, range(4)))

        self.assertEqual(len(sheets), 24)
        self.assertEqual(len({sheet["sheet_id"] for sheet in sheets}), 24)
        self.assertEqual(len({sheet["retry_key"] for sheet in sheets}), 24)
        for sheet in sheets:
            self.assertEqual(sheet["versions"]["old"]["searches"], 1601)
            self.assertEqual(sheet["versions"]["new"]["searches"], 1600)
            self.assertEqual(sheet["change_exact"],
                             {"numerator": 1, "denominator": 2561600})
            self.assertEqual(sheet["direction"], "up")

        p95 = percentile_linear(latencies, 95)
        self.assertLessEqual(p95, 60.0,
                             msg=f"p95 open latency {p95:.2f}ms exceeded 60ms; "
                                 f"sorted={[round(x, 2) for x in sorted(latencies)]}")

        stored = self.catalog.handover_sheets(PUBLISHER, limit=100)["sheets"]
        self.assertEqual(len(stored), 25)  # 24 张并发单 + 1 张预热单

    def test_concurrent_same_key_shares_one_sheet_and_one_audit_event(self):
        self.seed_volumes()
        workers = 4
        gate = Barrier(workers)
        payload = {"district": "同号并发"}

        def open_shared(_):
            gate.wait(timeout=5)
            return self.catalog.create_handover_sheet(
                VIEWER, dict(payload), "concurrent-shared-key")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(open_shared, range(workers)))
        self.assertEqual(results, [results[0]] * workers)
        events = [event["action"] for event in self.catalog.events(PUBLISHER)]
        self.assertEqual(events.count("handover_sheet"), 1)
        stored = self.catalog.handover_sheets(VIEWER, limit=100)["sheets"]
        self.assertEqual(len(stored), 1)


VIEW_TOKEN = "handover-viewer-token-local-0001"
PUBLISH_TOKEN = "handover-publisher-token-local-0002"


class HandoverHttpTests(CatalogCase):
    def setUp(self):
        super().setUp()
        tokens = {VIEW_TOKEN: VIEWER, PUBLISH_TOKEN: PUBLISHER}
        self.server = create_server(("127.0.0.1", 0), self.catalog, tokens)
        self.thread = Thread(target=self.server.serve_forever,
                             kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.catalog.handover_seed(PUBLISHER)

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, verb, path, token=VIEW_TOKEN, body=None, key=None):
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(verb, path, data, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_http_sheet_change_retry_and_old_receipt_query(self):
        status, stats = self.request("GET", "/v1/handover/stats")
        self.assertEqual(status, 200)
        self.assertEqual(stats["change_exact"],
                         {"numerator": 1, "denominator": 2561600})

        status, sheet = self.request("POST", "/v1/handover/sheets",
                                     body={"district": "HTTP 片区"}, key="http-signoff")
        self.assertEqual(status, 200)
        self.assertLessEqual(relative_error(sheet["change"], EXPECTED_S0), TOLERANCE)
        self.assertEqual(sheet["direction"], "up")

        status, retry = self.request("POST", "/v1/handover/sheets",
                                     body={"district": "HTTP 片区"}, key="http-signoff")
        self.assertEqual(status, 200)
        self.assertEqual(retry, sheet)

        status, receipt = self.request(
            "POST", "/v1/handover/receipts",
            body={"receipt_id": handover.STORY_OLD_SUPPLEMENT, "version": "old"})
        self.assertEqual(status, 200)
        self.assertTrue(receipt["recorded"])
        status, duplicate = self.request(
            "POST", "/v1/handover/receipts",
            body={"receipt_id": handover.STORY_OLD_SUPPLEMENT, "version": "old"})
        self.assertEqual(status, 200)
        self.assertFalse(duplicate["recorded"])

        status, listed = self.request("GET", "/v1/handover/receipts?version=old")
        self.assertEqual(status, 200)
        self.assertIn(handover.STORY_OLD_SUPPLEMENT,
                      [row["receipt_id"] for row in listed["receipts"]])

        status, fetched = self.request(
            "GET", "/v1/handover/sheets?key=http-signoff")
        self.assertEqual(status, 200)
        self.assertEqual(fetched["sheet_id"], sheet["sheet_id"])

    def test_http_requires_authentication_and_retry_key(self):
        status, _ = self.request("GET", "/v1/handover/stats", token=None)
        self.assertEqual(status, 401)
        status, body = self.request("POST", "/v1/handover/sheets",
                                    body={"district": "无号"})
        self.assertEqual(status, 400)
        self.assertIn("error", body)


class HandoverCliTests(CatalogCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "app", "--db", str(self.database), *args],
            capture_output=True, text=True, timeout=20)

    def test_cli_story_command_verifies_entire_timeline(self):
        result = self.run_cli("handover-story")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["passed"], json.dumps(report["checks"], ensure_ascii=False))
        self.assertAlmostEqual(report["signoff_sheet"]["change"], EXPECTED_S0,
                               delta=EXPECTED_S0 * 1e-9)

    def test_cli_seed_stats_and_receipt_query(self):
        seed = self.run_cli("handover-seed")
        self.assertEqual(seed.returncode, 0, seed.stderr)
        stats = json.loads(self.run_cli("handover-stats").stdout)
        self.assertEqual(stats["change_exact"],
                         {"numerator": 1, "denominator": 2561600})
        # 通过 JSON 文件输入登记补回回执。
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         dir=str(self.database.parent)) as handle:
            json.dump({"receipt_id": "CLI-OLD-1", "version": "旧版"}, handle)
            input_path = handle.name
        try:
            recorded = self.run_cli("handover-receipt", input_path)
            self.assertEqual(recorded.returncode, 0, recorded.stderr)
            self.assertTrue(json.loads(recorded.stdout)["recorded"])
            listed = self.run_cli("handover-receipts", "--version", "old")
            self.assertEqual(listed.returncode, 0, listed.stderr)
            ids = [row["receipt_id"] for row in json.loads(listed.stdout)["receipts"]]
            self.assertIn("CLI-OLD-1", ids)
        finally:
            import os
            os.unlink(input_path)
