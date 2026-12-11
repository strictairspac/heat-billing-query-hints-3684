from .hints import identifier, phrase, suggestable


def apply(command, payload, records, policy, context):
    epoch = payload.get("edition")
    if type(epoch) is not int or epoch != policy["edition"]:
        raise ValueError("检索指引已换版")
    period = identifier(payload.get("period"))
    words = phrase(payload.get("query_phrase"))
    hint = identifier(payload.get("hint"))
    if not words:
        raise ValueError("待审短语为空")
    identifier(payload.get("review_slip"))
    table = dict(policy["accepted"].get(period, {}))
    if command == "approve_hint":
        candidates = [row["id"] for row in records if row.get("kind") == "hint" and
                      row.get("time_range") == period and row.get("published") is True]
        if hint not in candidates:
            raise ValueError("指引与账期不一致")
        support = suggestable(records, period)
        if len(support[words, hint]) < policy["min_units"]:
            raise ValueError("办结样本独立住户数不足")
        viable = [candidate for candidate in candidates if len(support[words, candidate]) >= policy["min_units"]]
        if len(viable) != 1 or words in table:
            raise ValueError("短语对应多个办结指引或已生效")
        table[words] = hint
    elif command == "withdraw_hint":
        if table.get(words) != hint:
            raise ValueError("账期短语未生效")
        del table[words]
    else:
        raise ValueError("未知审核操作")
    updated = {**policy, "edition": epoch + 1, "accepted": {**policy["accepted"], period: table}}
    return {"policy": updated, "response": {"period": period, "phrase": words, "hint": hint,
                                            "edition": updated["edition"]}}
