from nonebot.adapters.qq import C2CMessageCreateEvent, GroupAtMessageCreateEvent


def qq_message(group: bool, text: str) -> GroupAtMessageCreateEvent | C2CMessageCreateEvent:
    data = {"id": "msg-0007", "timestamp": "2026-01-01T12:00:00+08:00"}
    if group:
        return GroupAtMessageCreateEvent.model_validate({
            **data,
            "content": f" {text}",
            "group_id": "1234",
            "group_openid": "group-007",
            "author": {"id": "member-A", "member_openid": "member-A", "bot": False, "member_role": "member"},
        })
    return C2CMessageCreateEvent.model_validate({
        **data, "content": text, "author": {"id": "000123", "user_openid": "000123"},
    })
