from unittest import TestCase

from app.domain.contracts import POLICY, RECORDS
from app.domain.engine import evaluate
from app.domain.workflow import apply

CONTEXT = {"actor": "demo-viewer", "role": "viewer", "generation": 1, "revision": 1}


class WorkflowTests(TestCase):
    def result(self, query, records=RECORDS, policy=POLICY):
        return evaluate(query, records, policy, CONTEXT)

    def test_live_change_recomputes_result(self):
        query = {'period': 'DEC26', 'text': 'valve hours'}
        change = apply('approve_hint', {'period': 'DEC26',
 'query_phrase': 'valve hours',
 'hint': 'H-10',
 'edition': 1,
 'review_slip': 'REV-21'}, RECORDS, POLICY, CONTEXT)
        by_id = {row["id"]: row for row in RECORDS}
        for record in change.get("changes", []):
            if record.get("withdrawn"):
                by_id.pop(record["id"], None)
            else:
                by_id[record["id"]] = record
        before = self.result(query)["items"]
        after = self.result(query, list(by_id.values()), change.get("policy", POLICY))["items"]
        key = lambda matches: matches[0]["id"] if matches else None
        self.assertEqual(key(after), 'H-10')
        self.assertNotEqual(key(before), key(after))

    def test_settled_samples_alone_do_not_publish_alias(self):
        query = {'period': 'DEC26', 'text': 'valve hours'}
        result = self.result(query)
        self.assertEqual(result["status"], 'refer_to_billing_desk')

    def test_direct_title_finds_current_evidence(self):
        query = {'period': 'DEC26', 'text': 'ＭＥＴＥＲ session duration'}
        result = self.result(query)
        self.assertEqual(result["items"][0]["id"], 'H-10')

    def test_same_alias_may_be_a_previous_period_title(self):
        query = {'period': 'NOV26', 'text': 'valve hours'}
        result = self.result(query)
        self.assertEqual(result["items"][0]["id"], 'H-30')

    def test_reject_nontext(self):
        query = {'period': 'DEC26', 'text': False}
        with self.assertRaises(ValueError):
            self.result(query)

    def test_punctuation_prompts_for_phrase(self):
        query = {'period': 'DEC26', 'text': '...'}
        result = self.result(query)
        self.assertEqual(result["status"], 'ask_for_phrase')

    def test_do_not_use_other_period_evidence(self):
        query = {'period': 'JAN27', 'text': 'valve hours'}
        result = self.result(query)
        self.assertEqual(result["items"], [])

    def test_single_independent_unit_is_insufficient(self):
        payload = {'period': 'DEC26',
 'query_phrase': 'valve hours',
 'hint': 'H-20',
 'edition': 1,
 'review_slip': 'REV-21'}
        with self.assertRaisesRegex(ValueError, '住户数不足'):
            apply('approve_hint', payload, RECORDS, POLICY, CONTEXT)

    def test_reject_review_against_previous_edition(self):
        payload = {'period': 'DEC26',
 'query_phrase': 'valve hours',
 'hint': 'H-10',
 'edition': 2,
 'review_slip': 'REV-21'}
        with self.assertRaisesRegex(ValueError, '已换版'):
            apply('approve_hint', payload, RECORDS, POLICY, CONTEXT)

    def test_reject_publishing_a_hint_from_another_period(self):
        payload = {'period': 'DEC26',
 'query_phrase': 'valve hours',
 'hint': 'H-30',
 'edition': 1,
 'review_slip': 'REV-21'}
        with self.assertRaisesRegex(ValueError, '账期不一致'):
            apply('approve_hint', payload, RECORDS, POLICY, CONTEXT)
