from nonebot.adapters.qq import Bot, GroupMessageCreateEvent


def install_group_supplier():
    from nonebot_plugin_uninfo.adapters.qq.main import fetcher

    @fetcher.supply
    async def group_message(bot: Bot, event: GroupMessageCreateEvent):
        member = event.author
        return {
            "user_id": member.member_openid, "group_id": event.group_openid,
            "name": getattr(member, "username", "") or "",
            "nickname": getattr(member, "member_nickname", "") or "",
            "avatar": f"https://q.qlogo.cn/qqapp/{bot.self_id}/{member.member_openid}/100",
        }
