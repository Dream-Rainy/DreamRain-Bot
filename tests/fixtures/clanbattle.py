"""Create the subset of the bot schema needed by isolated battle database tests."""


def create_battle_tables(connection):
    from src.platform_identity import TABLES as identity_tables
    from src.plugins.priconne.clanbattle.ownership import TABLES as battle_tables, QUEUE_MODELS
    from src.plugins.priconne.orm.models import BattleReminder, Record

    from src.game_account_models import TABLES as account_tables

    for table in (*identity_tables, *battle_tables, Record.__table__, BattleReminder.__table__, *account_tables, *(model.__table__ for model in QUEUE_MODELS)):
        table.create(connection)


async def queue_owners(session, group, user):
    from src.platform_identity import ProviderKey, resolve

    return {"group_uuid": await resolve(session, ProviderKey.onebot("group", group)),
            "user_uuid": await resolve(session, ProviderKey.onebot("user", user))}
