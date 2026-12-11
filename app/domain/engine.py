from fractions import Fraction

from .hints import identifier, phrase, suggestable, vocabulary


def evaluate(query, records, policy, context):
    period = identifier(query.get("period"))
    source = phrase(query.get("text", ""))
    if not source:
        return {"items": [], "status": "ask_for_phrase"}
    tokens = vocabulary(source)
    hits = []
    rules = policy["accepted"]
    evidence = suggestable(records, period)
    for row in records:
        if row.get("kind") != "hint" or row.get("time_range") != period or row.get("published") is not True:
            continue
        try:
            word_sets = [(vocabulary(phrase(row["title"])), "title")]
            hint_id = identifier(row["id"])
            if not isinstance(row["proof"], str) or not row["proof"].strip():
                continue
        except (ValueError, TypeError, KeyError):
            continue
        word_sets.extend((vocabulary(alias), alias) for alias, target in rules.get(period, {}).items()
                         if target == hint_id and len(evidence[alias, hint_id]) >= policy["min_units"])
        score, route = max((Fraction(len(tokens & vocab), len(tokens | vocab)), route)
                           for vocab, route in word_sets)
        if score < Fraction(1, 2):
            continue
        hits.append((score, {"id": hint_id, "evidence_request": row["proof"], "basis": route,
                             "confirmed_units": len(evidence[route, hint_id]) if route != "title" else 0}))
    hits.sort(key=lambda entry: (-entry[0], entry[1]["id"]))
    return {"items": [item for _, item in hits], "status": "approved_hints" if hits else "refer_to_billing_desk",
            "period": period, "dictionary_edition": policy["edition"]}
