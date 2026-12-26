from types import SimpleNamespace

import nonebot
from tests.fixtures.clanbattle import create_battle_tables, queue_owners
import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


@pytest_asyncio.fixture
async def console(app, monkeypatch, tmp_path):
    nonebot.require("src.plugins.management")
    from src.plugins import management
    from src.plugins.priconne import clanbattle
    from src.plugins.priconne.clanbattle import web
    from src.plugins.permission_admin.core import get_permission_manager
    management.portal.sessions.clear()
    monkeypatch.setattr(nonebot.get_driver().config, "superusers", {"999"})
    permission = get_permission_manager()
    monkeypatch.setattr(permission, "_global_blacklist", set())
    monkeypatch.setattr(permission, "_by_plugin", {})
    roles = {123: "member", 456: "admin"}
    class Bot:
        self_id = "10000"
        async def get_group_member_info(self, *, group_id, user_id, **kwargs):
            if group_id != 789 or (user_id not in roles and user_id != 10000):
                raise ValueError("not a member")
            return {"user_id": user_id, "role": roles.get(user_id, "member")}
    monkeypatch.setattr(web, "get_bot", lambda bot_id: Bot())
    monkeypatch.setattr(clanbattle, "_push_settings", {})
    monkeypatch.setattr(clanbattle, "clan_path", str(tmp_path))
    api = FastAPI()
    api.include_router(management.portal.router)
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://console.internal") as client:
        def login(uid, group=789):
            member = management.portal.sessions.issue(platform_id=str(uid), adapter="onebot", label=f"成员{uid}", bot_id="10000", group_id=group)
            client.headers["Authorization"] = "Bearer " + member.key
            return member
        yield SimpleNamespace(client=client, login=login, portal=management.portal, roles=roles,
                              permission=permission, clan=clanbattle, web=web, path=tmp_path)
    management.portal.sessions.clear()


@pytest_asyncio.fixture
async def editors(console, uuid_storage, monkeypatch):
    import asyncio, json, time
    from collections import defaultdict
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from src.plugins.priconne.clanbattle import sql
    from src.plugins.priconne.clanbattle.period import BattlePeriod
    from src.plugins.priconne.clanbattle.carryover import game_day_start
    from src.plugins.priconne.orm.models import Record, Apply
    from src.plugins.priconne import storage
    c = console
    monkeypatch.setattr(storage, 'CLANBATTLE_DATA_DIR', c.path)
    monkeypatch.setattr(sql, '_correction_workers', asyncio.Semaphore(2))
    monkeypatch.setattr(sql, '_group_writes', defaultdict(asyncio.Lock))
    now = int(time.time()); start = game_day_start(now) - 2*86400
    period = BattlePeriod(42, start, start+5*86400-5*3600)
    config = {'clan_battle_id':42, 'member_by_id':{'123':'成员甲','456':'成员乙'},
              'record_coverage':{'event_id':42,'start':start,'through':now,'complete':True}}
    directory = c.path/'789'; directory.mkdir()
    (directory/'clanbattle.json').write_text(json.dumps(config), encoding='utf-8')
    async def schedule(**kwargs): return period
    monkeypatch.setattr(c.clan,'get_period',schedule)
    monkeypatch.setattr(sql,'clan_path',str(c.path))
    engine=create_async_engine('sqlite+aiosqlite:///:memory:');sessions=async_sessionmaker(engine)
    from src.plugins.platform_adapter import identity
    monkeypatch.setattr(identity, "get_session", sessions)
    monkeypatch.setattr(sql,'get_session',sessions)
    async with engine.begin() as conn:
        await conn.run_sync(create_battle_tables)
    async with sessions() as session:
        for log, killed, uid in [(1,True,123),(2,False,123),(3,False,456)]:
            fields={col.name:0 for col in Record.__table__.columns if col.name!='id'}
            fields.update(group_id=789,pcrid=uid,name='成员甲' if uid==123 else '成员乙',lap=39,boss='1' if log==1 else '2',
                          time=game_day_start(now)+log*10,damage=1000000000 if killed else 300000000,flag=0,
                          battle_log_id=100+log,remain_time=90,battle_time=90,
                          settlement={'event_id':42,'killed':killed,'history_id':log,
                                      'history_damage':1000000 if killed else 300000000,
                                      **({'manual_flag':1,'report':{'max_hp':1000000,'totals':{'123':1000000},'observed_at':now}} if killed else {})})
            session.add(Record(**fields))
        session.add(Apply(**(await queue_owners(session, 789, 123)),boss=2,time=now-1,text='等待确认'))
        await session.commit()
    c.sql, c.sessions, c.period, c.directory = sql,sessions,period,directory
    try: yield c
    finally: await engine.dispose()


@pytest_asyncio.fixture
async def live_editors(editors, monkeypatch):
    import time
    from src.plugins.priconne.orm.models import Apply, Tree, Subscribe
    c = editors
    now = int(time.time())
    bosses = [dict(order=n, lap_num=39, stage='D', current_hp=hp, max_hp=500000000,
                   available=True, fighter_num=0)
              for n, hp in enumerate([500000000,150000000,50000000,200000000,300000000], 1)]
    snapshot = dict(time=now, clan_battle_id=c.period.id, bosses=bosses, records_synced_at=now,
                    record_sync_ok=True, monitor_qq_id=456)
    monkeypatch.setattr(c.clan, 'run_group', {789:{'snapshot':snapshot}})
    monkeypatch.setattr(c.clan, 'clanbattle_info', {789:SimpleNamespace(loop_check=True)})
    calls = []
    async def member(**kwargs):
        calls.append(kwargs)
        if kwargs['user_id'] == 999:
            raise RuntimeError('nickname unavailable')
        return dict(user_id=kwargs['user_id'], role=c.roles.get(kwargs['user_id'], 'member'), card='成员'+str(kwargs['user_id']))
    monkeypatch.setattr(c.web, 'get_bot', lambda _:SimpleNamespace(self_id='10000', get_group_member_info=member))
    async with c.sessions() as session:
        session.add_all([Apply(**(await queue_owners(session, 789, 123)), boss=1, time=now-10, text='本期申请'),
                         Apply(**(await queue_owners(session, 789, 888)), boss=1, time=c.period.start-1, text='上期申请'),
                         Tree(**(await queue_owners(session, 789, 777)), boss=2, time=now+60, text='未来挂树'),
                         Tree(**(await queue_owners(session, 789, 999)), boss=3, time=now-10, text='本期挂树'),
                         Subscribe(**(await queue_owners(session, 789, 999)), boss=3, lap=0, text='不限周目预约')])
        await session.commit()
    c.calls, c.now, c.snapshot = calls, now, snapshot
    c.login(456)
    return c


async def test_online_queue_uses_no_battles_and_only_resolves_visible_unique_members(live_editors, monkeypatch):
    from src.plugins.priconne.clanbattle import service
    c = live_editors
    def no_records(*args):
        pytest.fail('登记队列不需要战绩分析')
    monkeypatch.setattr(service, 'RecordDao', no_records)
    response = await c.client.get('/manage/api/clanbattle/queues')
    assert response.status_code == 200, response.text
    rows = response.json()['report']['sections'][0][2]
    assert len(rows) == 4 and 'QQ 999' in str(rows) and '成员123' in str(rows)
    assert '上期申请' not in str(rows) and '未来挂树' not in str(rows)
    assert sorted(call['user_id'] for call in c.calls if not call.get('no_cache')) == [123,999]
    assert len([call for call in c.calls if call.get('no_cache')]) == 2


@pytest.mark.parametrize('view,state', [('daily','ended'), ('carryover','ended'),
                                        ('carryover','unbound'), ('status','no_bosses')])
async def test_reports_without_damage_context_never_read_records(live_editors, monkeypatch, view, state):
    import json
    from src.plugins.priconne.clanbattle import service
    c = live_editors
    def no_records(*args):
        pytest.fail('该分支不需要读取战绩')
    monkeypatch.setattr(service, 'RecordDao', no_records)
    if state == 'ended':
        monkeypatch.setattr(service, 'time', SimpleNamespace(time=lambda:c.period.end))
    elif state == 'unbound':
        config = json.loads((c.directory/'clanbattle.json').read_text(encoding='utf-8'))
        config['clan_battle_id'] -= 1
        (c.directory/'clanbattle.json').write_text(json.dumps(config), encoding='utf-8')
    else:
        c.snapshot.pop('bosses')
    response = await c.client.get('/manage/api/clanbattle/'+view)
    assert response.status_code == 200, response.text
    assert not [call for call in c.calls if not call.get('no_cache')]
    if view == 'daily':
        assert '已结束' in response.json()['report']['note']
    elif view == 'carryover':
        assert response.json()['report']['sections'][0][2] == []


async def test_should_show_the_monitors_current_group_card_on_the_web_status_page(live_editors, monkeypatch):
    from src.plugins.priconne import monitor_accounts as accounts

    c = live_editors
    monkeypatch.setenv("PRICONNE_CREDENTIAL_KEY", "test-key")
    async with c.sessions.begin() as db:
        subjects = await queue_owners(db, 789, 123)
    room, owner = subjects["group_uuid"], subjects["user_uuid"]
    await accounts.bind(owner, {}, "701", "fixture-token")
    await accounts.configure(room, owner, c.period.id, "10000")
    lease = await accounts.claim(room, c.period.id)
    await accounts.checkpoint(lease, {**c.snapshot, "monitor_name": "游戏角色"})

    response = await c.client.get("/manage/api/clanbattle/status")

    assert response.status_code == 200
    sections = response.json()["report"]["sections"]
    assert next(rows for _, columns, rows, _ in sections if "监控人" in columns)[0][0] == "成员123"


async def test_online_status_keeps_damage_colors_and_skips_queue_nicknames(live_editors):
    from src.plugins.priconne.orm.models import Record
    c = live_editors
    async with c.sessions() as session:
        for boss in range(1,6):
            for i in range(6):
                fields = {col.name:0 for col in Record.__table__.columns if col.name != 'id'}
                fields.update(group_id=789, pcrid=9000+boss*2+i//3, name='样本', lap=39, boss=str(boss),
                              time=c.now-3600-boss*10-i, damage=100000000, flag=0, battle_log_id=90000+boss*10+i,
                              remain_time=90, battle_time=90,
                              settlement={'event_id':c.period.id, 'manual_flag':0, 'killed':False})
                session.add(Record(**fields))
        await session.commit()
    response = await c.client.get('/manage/api/clanbattle/status')
    assert response.status_code == 200, response.text
    rows = next(section[2] for section in response.json()['report']['sections'] if section[0] == '五王进度')
    assert [row[1]['zone'] for row in rows] == ['健康','建议合刀','烂尾','建议合刀','准备合刀']
    assert rows[0][1]['color'] == '#22C55E' and rows[2][1]['color'] == '#EF4444'
    assert [row[4] for row in rows] == [1,1,0,0,0]
    assert [row[5] for row in rows] == [0,0,1,0,0]
    assert not [call for call in c.calls if not call.get('no_cache')]


async def test_people_self_binding_collision_cleanup_and_failed_save(editors, monkeypatch):
    c=editors;c.login(123)
    async def people():return (await c.client.get('/manage/api/clanbattle/people')).json()
    data=await people()
    body={'period_id':42,'expected':data['version'],'qq':'123','uid':'123'}
    assert (await c.client.post('/manage/api/clanbattle/people/link',json=body)).status_code==200
    c.login(456)
    body.update(expected=(await people())['version'],qq='456')
    assert (await c.client.post('/manage/api/clanbattle/people/link',json=body)).status_code==409
    c.login(123);body.update(qq='456',uid=None)
    assert (await c.client.post('/manage/api/clanbattle/people/link',json=body)).status_code==403
    c.login(456);data=await people();body.update(expected=data['version'],qq='123',uid=None)
    from src.plugins.priconne.clanbattle import ownership
    async def fail(*args, **kwargs):raise OSError('storage unavailable')
    with monkeypatch.context() as patch:
        patch.setattr(ownership,'write_file',fail)
        assert (await c.client.post('/manage/api/clanbattle/people/link',json=body)).status_code==503
    assert (await people())['version']==body['expected']
    assert (await c.client.post('/manage/api/clanbattle/people/link',json=body)).status_code==200


async def test_registration_cleanup_rejects_stale_content_and_wrong_period(editors):
    from src.plugins.priconne.orm.models import Apply
    from sqlalchemy import update, select
    c=editors;c.login(456)
    data=(await c.client.get('/manage/api/clanbattle/people')).json()
    registration=next(e for row in data['items'] for e in row['registrations'])
    body={'period_id':42, 'expected':registration['expected'],'kind':'apply','id':registration['id']}
    async with c.sessions() as session:
        await session.execute(update(Apply).values(text='新留言'));await session.commit()
    assert (await c.client.post('/manage/api/clanbattle/queues/delete',json=body)).status_code==409
    data=(await c.client.get('/manage/api/clanbattle/people')).json()
    body['expected']=next(e for row in data['items'] for e in row['registrations'])['expected']
    body['period_id']=43
    assert (await c.client.post('/manage/api/clanbattle/queues/delete',json=body)).status_code==409
    body['period_id']=42
    assert (await c.client.post('/manage/api/clanbattle/queues/delete',json=body)).status_code==200
    async with c.sessions() as session: assert list((await session.execute(select(Apply))).scalars())==[]


async def test_correction_preview_save_undo_and_collection_cannot_revive_old_override(editors):
    from src.plugins.priconne.orm.models import Record
    from sqlalchemy import select
    c=editors;c.login(123)
    base='/manage/api/clanbattle/records/2/'
    body={'period_id':42,'flag':'comp','source_id':1,'reason':'核对90秒满补来源'}
    assert (await c.client.post(base+'preview',json=body)).status_code==403
    c.login(456)
    before=(await c.client.get('/manage/api/clanbattle/records/2')).json()['record']
    assert before['flag'] is None
    preview=await c.client.post(base+'preview',json=body)
    assert preview.status_code==200,preview.text
    assert preview.json()['after']['records'][1]['carry_source_id']==1
    assert preview.json()['before']['knife_label']=='1～1.5刀'
    assert preview.json()['after']['knife_label']=='1刀'
    assert (await c.client.get('/manage/api/clanbattle/records/2')).json()['record']['revision']==0
    save=await c.client.post(base+'save',json={**body,'expected':preview.json()['version']})
    assert save.status_code==200,save.text
    detail=(await c.client.get('/manage/api/clanbattle/records/2')).json()['record']
    assert detail['manual_flag']==.5 and detail['revision']==1 and detail['history'][0]['actor']=='456'
    stale=await c.sql.RecordDao(789,c.period).get_settlement_records(c.period.start,c.period.end)
    undo={**body,'flag':'auto','source_id':None,'reason':'恢复保守推断'}
    preview=(await c.client.post(base+'preview',json=undo)).json()
    assert (await c.client.post(base+'save',json={**undo,'expected':preview['version']})).status_code==200
    await c.sql.RecordDao(789,c.period).save_settlement_facts(stale)
    detail=(await c.client.get('/manage/api/clanbattle/records/2')).json()['record']
    assert detail['flag'] is None and detail['manual_flag'] is None and detail['revision']==2
    assert len(detail['history'])==2 and detail['history'][-1]['after']=={}
    assert detail['damage']==300000000 and detail['raw_flag']==0 and detail['battle_time']==90
    assert (await c.client.post('/manage/api/clanbattle/records/3/save',json={**body,'expected':preview['version']})).status_code==409


async def test_new_collection_invalidates_preview_and_known_conflicts_never_write(editors):
    from sqlalchemy import update, select
    from src.plugins.priconne.orm.models import Record
    c=editors;c.login(456)
    base='/manage/api/clanbattle/records/2/'
    body={'period_id':42,'flag':'comp','source_id':1,'reason':'确认补偿'}
    preview=(await c.client.post(base+'preview',json=body)).json()
    async with c.sessions() as session:
        await session.execute(update(Record).where(Record.id==3).values(damage=300000001));await session.commit()
    assert (await c.client.post(base+'save',json={**body,'expected':preview['version']})).status_code==409
    assert (await c.client.post(base+'preview',json={**body,'source_id':3})).status_code==409
    # The source is a confirmed kill: reclassifying it as an ordinary non-kill is impossible.
    assert (await c.client.post('/manage/api/clanbattle/records/1/preview',json={**body,'flag':'full','source_id':None})).status_code==409
    async with c.sessions() as session:
        record=(await session.execute(select(Record).where(Record.id==2))).scalar_one()
        assert 'correction_history' not in record.settlement


async def test_auth_expiry_logout_scope_and_unknown_dispatch(console):
    c = console
    assert (await c.client.get("/manage/api/me")).status_code == 401
    member = c.login(123)
    assert (await c.client.get("/manage/api/me")).json()["group_id"] == 789
    assert (await c.client.get("/manage/api/not-a-module/status")).status_code == 404
    assert (await c.client.get("/manage/api/clanbattle/settings?group=790")).status_code == 403
    assert (await c.client.post("/manage/api/clanbattle/status", json={})).status_code == 405
    assert (await c.client.post("/manage/api/logout", json={})).status_code == 200
    assert (await c.client.get("/manage/api/me")).status_code == 401
    member = c.login(123)
    member.expires = 0
    assert (await c.client.get("/manage/api/me")).status_code == 401


async def test_group_roles_are_current_and_plugin_blocks_apply(console):
    from src.plugins.permission_admin.core import _PluginEntry
    c = console
    c.login(123)
    response = await c.client.get("/manage/api/clanbattle/settings")
    assert response.status_code == 200 and response.json()["editable"] is False
    body = {"expected": {"broadcast": True, "rankline": False}, "changes": {"broadcast": False}}
    assert (await c.client.post("/manage/api/clanbattle/settings", json=body)).status_code == 403
    c.login(456)
    c.roles[456] = "member"
    assert (await c.client.post("/manage/api/clanbattle/settings", json=body)).status_code == 403
    c.roles.pop(456)
    assert (await c.client.get("/manage/api/clanbattle/settings")).status_code == 403
    c.login(999, None)
    assert (await c.client.get("/manage/api/clanbattle/settings?group=790")).status_code == 403
    c.login(123)
    c.permission._by_plugin["priconne"] = _PluginEntry(blocked_groups={789})
    assert (await c.client.get("/manage/api/clanbattle/settings")).status_code == 403
    c.permission._global_blacklist.add(123)
    assert (await c.client.get("/manage/api/me")).status_code == 403


async def test_settings_conflict_save_failure_and_qq_share_storage(console, monkeypatch):
    c = console
    c.login(456)
    url = "/manage/api/clanbattle/settings"
    original = (await c.client.get(url)).json()["settings"]
    body = {"expected": original, "changes": {"broadcast": False}}
    assert (await c.client.post(url, json=body)).json()["settings"]["broadcast"] is False
    saved = (c.path / "push_settings.json").read_bytes()
    assert c.clan._push_settings["789"]["broadcast"] is False
    assert (await c.client.post(url, json=body)).status_code == 409
    from src.plugins.priconne.clanbattle.service import update_push_settings
    await update_push_settings(789, "10000", {"rankline": True}, actor="QQ456")
    current = (await c.client.get(url)).json()["settings"]
    assert current == {"broadcast": False, "rankline": True}
    async def fail(*args):
        raise OSError("disk unavailable")
    monkeypatch.setattr(c.clan, "save_json", fail)
    saved = (c.path / "push_settings.json").read_bytes()
    assert (await c.client.post(url, json={"expected": current, "changes": {"broadcast": True}})).status_code == 503
    assert (await c.client.get(url)).json()["settings"] == current
    assert (c.path / "push_settings.json").read_bytes() == saved
    assert (await c.client.post(url, json={"expected": current, "changes": {"password": "secret"}})).status_code == 422


async def test_management_alias_uses_real_identity_and_original_approval(console, seeded_song_db, monkeypatch):
    from arcade_helper.storage.tortoise.catalog_models import GameSong
    from tests.fixtures.song_seed import MAI_SONG_TITLE
    c = console
    monkeypatch.setattr(nonebot.get_driver().config, "superusers", {"456", "789"})
    song = await GameSong.get(title=MAI_SONG_TITLE, game_code="maimai")
    c.login(456, None)
    body = {"payload": {"game_song_id": song.id, "text": "统一后台别名", "scope": "work", "origin_game": "maimai"},
            "idempotency_key": "console-alias", "reason": "实际审批验收"}
    response = await c.client.post("/manage/api/aliases/requests", json=body)
    assert response.status_code == 200, response.text
    request_id = response.json()["id"]
    decision = {"version": 1, "approve": True, "reason": "确认"}
    assert (await c.client.post(f"/manage/api/aliases/requests/{request_id}/review", json=decision)).status_code == 403
    c.login(789, None)
    result = await c.client.post(f"/manage/api/aliases/requests/{request_id}/review", json=decision)
    assert result.status_code == 200, result.text
    detail = await c.client.get(f"/manage/api/aliases/requests/{request_id}")
    assert detail.json()["status"] == "approved"


async def test_management_relay_serves_only_static_assets_and_no_bot_api():
    from html.parser import HTMLParser
    from scripts.management_relay import create_app
    app = create_app(token="a" * 32, public_url="http://127.0.0.1")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as c:
        index = await c.get('/manage/')
        for path in (
            '/manage/clanbattle/',
            '/manage/aliases/',
            '/manage/login/',
            '/manage/account/',
            '/manage/permissions/',
        ):
            response = await c.get(path)
            assert response.status_code == 200 and response.content == index.content
            assert response.headers['content-type'].startswith('text/html')
        class Assets(HTMLParser):
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag in ('link', 'script'):self.urls.append(attrs.get('href', attrs.get('src')))
        assets = Assets();assets.urls = [];assets.feed(index.text)
        assert any(url.startswith("/manage/assets/") and url.endswith(".js") for url in assets.urls)
        assert any(url.startswith("/manage/assets/") and url.endswith(".css") for url in assets.urls)
        assert "/arcade/aliases/relay.js" not in assets.urls
        assert "script-src 'self'" in index.headers.get("content-security-policy", "")
        assert "style-src 'self' 'unsafe-inline'" in index.headers.get("content-security-policy", "")
        assert index.headers.get("cache-control") == "no-cache"
        for path in assets.urls:
            assert path.startswith('/')
            response = await c.get(path)
            assert response.status_code == 200
            assert ('text/css' if path.endswith('.css') else 'javascript') in response.headers['content-type']
            if path.startswith("/manage/assets/"):
                assert "immutable" in response.headers.get("cache-control", "")
        assert (await c.get('/arcade/aliases/')).status_code == 200
        assert (await c.get("/arcade/aliases/alias-view.html")).headers["content-type"].startswith("text/html")
        assert (await c.get('/manage/api/me')).status_code == 401
        for path in ('/manage/unknown/', '/manage/clanbattle/people/', '/manage/clanbattle/app.js'):
            assert (await c.get(path)).status_code == 404
        assert (await c.get("/manage/%2e%2e/%2e%2e/.env")).status_code == 404


async def test_bridge_entry_is_per_session_and_legacy_default_stays_unchanged(console, monkeypatch):
    import asyncio, importlib
    from time import monotonic
    transport = importlib.import_module('src.plugins.management.bridge')
    from src.plugins.management.portal import PATH
    from src.plugins.chiffon_bot.app.web.relay_bridge import EditorBridge as AliasBridge
    created = []
    class Session:
        def __init__(self, url, token, *, handler, on_close):
            self.on_close = on_close;self.id = str(len(created));created.append(self)
        async def start(self, *, page_path=None):
            self.path = page_path or '/arcade/aliases/'
            self.deadline = monotonic()+600
            await asyncio.sleep(0)
            return 'https://relay.example'+self.path
        async def close(self):await self.on_close()
    monkeypatch.setattr(transport, 'EditorSession', Session)
    bridge = transport.EditorBridge(console.portal, 'https://relay.example', 'x'*32,
        api_path=PATH, base='/manage', page_path='/manage/')
    legacy = AliasBridge(console.portal, 'https://relay.example', 'x'*32)
    try:
        async def open_as(uid, path=None):
            return await bridge.open(platform_id=str(uid), adapter='onebot', label='fixture', bot_id='10000',
                group_id=789 if uid==1 else None, page_path=path)
        paths = ('/manage/clanbattle/', '/manage/aliases/', None)
        results = await asyncio.gather(*(open_as(uid, path) for uid, path in enumerate(paths,1)))
        assert results == ['https://relay.example'+path for path in ('/manage/clanbattle/', '/manage/aliases/', '/manage/')]
        assert bridge.page_path == '/manage/'
        assert sorted((m.platform_id, m.group_id or 0) for m in console.portal.sessions.members.values()) == [('1',789),('2',0),('3',0)]
        url = await legacy.open(platform_id='4', adapter='onebot', label='fixture', bot_id='10000')
        assert url == 'https://relay.example/arcade/aliases/'
    finally:
        await bridge.close();await legacy.close()
    assert not console.portal.sessions.members and not bridge.sessions and not legacy.sessions


async def test_group_proof_reused_only_within_request_and_never_after_role_change(console, monkeypatch):
    import asyncio
    from src.plugins.management.portal import request_scope
    c = console
    bot = c.web.get_bot('10000')
    original = bot.get_group_member_info
    calls = []
    async def member(**kwargs):
        calls.append((kwargs['group_id'], kwargs['user_id']))
        await asyncio.sleep(0)
        return await original(**kwargs)
    bot.get_group_member_info = member
    monkeypatch.setattr(c.web, 'get_bot', lambda _: bot)
    first = c.login(123)
    second = c.login(456)
    responses = await asyncio.gather(*(c.client.get('/manage/api/clanbattle/settings',
        headers={'Authorization':'Bearer '+identity.key}) for identity in (first, second)))
    assert [r.json()['editable'] for r in responses] == [False, True]
    assert sorted(calls) == sorted([(789,10000), (789,123), (789,10000), (789,456)])
    assert request_scope.get() is None
    c.roles[456] = 'member'
    body = {'expected':responses[1].json()['settings'], 'changes':{'broadcast':False}}
    calls.clear()
    assert (await c.client.post('/manage/api/clanbattle/settings', json=body)).status_code == 403
    assert calls == [(789,10000), (789,456)]
    calls.clear(); c.login(999)
    assert (await c.client.get('/manage/api/clanbattle/settings')).status_code == 200
    assert calls == [(789,10000)]
    calls.clear()
    monkeypatch.setattr(c.permission, "_capabilities", {"clanbattle.view": {123}})
    c.login(123, None)
    assert (await c.client.get('/manage/api/clanbattle/settings?group=790')).status_code == 403
    assert calls == [(790,10000)]


async def test_read_lifetime_stops_at_game_day_activity_start_and_final_midnight(editors, monkeypatch):
    from src.plugins.priconne.clanbattle import service
    c = editors
    for moment, boundary in [(c.period.start-.25, c.period.start),
                             (c.period.start+86400-.25, c.period.start+86400),
                             (c.period.end-.25, c.period.end), (c.period.start+100, c.period.start+110)]:
        monkeypatch.setattr(service, 'time', SimpleNamespace(time=lambda:moment))
        info = service.freshness(c.period)
        assert info['period_id'] == c.period.id and info['as_of'] == moment
        assert info['valid_until'] == boundary
    monkeypatch.setattr(service, 'time', SimpleNamespace(time=lambda:c.period.end+1))
    c.login(123)
    response = await c.client.get('/manage/api/clanbattle/daily')
    assert response.status_code == 200
    assert '已结束' in response.json()['report']['note']
    assert response.json()['freshness']['period_id'] == c.period.id


async def test_web_damage_tiers_read_real_sql_and_exclude_other_groups_periods_and_short_attacks(console, monkeypatch):
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from src.plugins.priconne.clanbattle import sql
    from src.plugins.priconne.clanbattle.period import BattlePeriod
    from src.plugins.priconne.orm.models import Record
    c = console
    period = BattlePeriod(42, 1790197200, 1790611200)
    async def schedule(**kwargs):
        return period
    async def config(path):
        return {"clan_battle_id": 42, "member_by_id": {"123": "成员"}}
    monkeypatch.setattr(c.clan, "get_period", schedule)
    monkeypatch.setattr(c.clan, "load_config", config)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine)
    from src.plugins.platform_adapter import identity
    monkeypatch.setattr(identity, "get_session", sessions)
    monkeypatch.setattr(sql, "get_session", sessions)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(create_battle_tables)
        async with sessions() as session:
            for log, (group, moment, seconds, damage) in enumerate([
                (789, period.start + 3600, 90, 50_000_000),
                (789, period.start + 7200, 57, 90_000_000),
                (790, period.start + 3600, 90, 900_000_000),
                (789, period.start - 1, 90, 800_000_000),
                (789, period.end, 90, 700_000_000)], 1):
                fields = {col.name: 0 for col in Record.__table__.columns if col.name != "id"}
                fields.update(group_id=group, pcrid=123, name="成员", lap=39, boss="2", time=moment,
                              damage=damage, battle_log_id=log, remain_time=seconds, battle_time=seconds)
                session.add(Record(**fields))
            await session.commit()
        c.login(123)
        response = await c.client.get("/manage/api/clanbattle/ranges")
        assert response.status_code == 200, response.text
        groups = response.json()["report"]["columns"][1]["groups"]
        assert groups == [{"range": "0.50亿", "count": 1, "members": [["成员", 1]]}]
    finally:
        await engine.dispose()
async def test_undo_can_remove_an_old_override_while_other_conflicts_remain(editors):
    from sqlalchemy import select
    from src.plugins.priconne.orm.models import Record
    c=editors;c.login(456)
    async with c.sessions() as session:
        rows=list((await session.execute(select(Record).where(Record.pcrid==123).order_by(Record.id))).scalars())
        rows[0].settlement={**rows[0].settlement,'manual_flag':0}
        rows[1].settlement={**rows[1].settlement,'manual_flag':.5,'manual_source':1}
        await session.commit()
    body={'period_id':42,'flag':'auto','source_id':None,'reason':'先撤销目标记录的旧覆盖，其他冲突继续核验'}
    preview=await c.client.post('/manage/api/clanbattle/records/2/preview',json=body)
    assert preview.status_code==200 and preview.json()['after']['status']=='conflict'
    saved=await c.client.post('/manage/api/clanbattle/records/2/save',json={**body,'expected':preview.json()['version']})
    assert saved.status_code==200 and saved.json()['after']['status']=='conflict'
    async with c.sessions() as session:
        row=(await session.execute(select(Record).where(Record.id==2))).scalar_one()
        assert 'manual_flag' not in row.settlement and row.settlement['correction_history'][-1]['after']=={}

async def test_freshness_only_updates_do_not_invalidate_an_unchanged_correction_preview(editors):
    import json, time
    from sqlalchemy import select
    from src.plugins.priconne.orm.models import Record
    c=editors;c.login(456)
    path=c.directory/'clanbattle.json'
    config=json.loads(path.read_text(encoding='utf-8'))
    config['record_coverage']['through']=int(time.time())-60
    path.write_text(json.dumps(config),encoding='utf-8')
    body={'period_id':42,'flag':'comp','source_id':1,'reason':'确认满补来源'}
    preview=await c.client.post('/manage/api/clanbattle/records/2/preview',json=body)
    assert preview.status_code==200,preview.text
    config['record_coverage']['through']=int(time.time())
    path.write_text(json.dumps(config),encoding='utf-8')
    async with c.sessions() as session:
        source=(await session.execute(select(Record).where(Record.id==1))).scalar_one()
        meta=dict(source.settlement)
        meta['report']={**meta['report'],'observed_at':int(time.time())+1}
        source.settlement=meta;await session.commit()
    saved=await c.client.post('/manage/api/clanbattle/records/2/save',json={**body,'expected':preview.json()['version']})
    assert saved.status_code==200,saved.text


@pytest.mark.parametrize('change', ['peer', 'insert', 'coverage', 'report_selection', 'heartbeat'])
async def test_correction_rechecks_changes_while_computation_does_not_hold_group_lock(editors, monkeypatch, change):
    import asyncio, json, threading
    from sqlalchemy import select
    from src.plugins.priconne.orm.models import Record
    c = editors; c.login(456)
    if change == 'report_selection':
        async with c.sessions() as session:
            for record_id, maximum, stamp in [(2, 900000000, 20), (3, 1000000000, 10)]:
                row = (await session.execute(select(Record).where(Record.id == record_id))).scalar_one()
                row.settlement = {**row.settlement, 'report':dict(max_hp=maximum,
                    totals={'123':300000000, '456':300000000}, observed_at=stamp)}
            await session.commit()
    path = '/manage/api/clanbattle/records/2/'
    body = dict(period_id=42, flag='comp', source_id=1, reason='核验计算期间的数据变化')
    preview = (await c.client.post(path+'preview', json=body)).json()
    entered, release = threading.Event(), threading.Event()
    prepare = c.sql._prepare_correction
    def pause(*args):
        result = prepare(*args)
        entered.set()
        assert release.wait(10), 'test did not release correction worker'
        return result
    monkeypatch.setattr(c.sql, '_prepare_correction', pause)
    pending = asyncio.create_task(c.client.post(path+'save', json={**body, 'expected':preview['version']}))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        async def collect():
            async with c.sql.group_write_lock(789):
                if change in ('coverage', 'heartbeat'):
                    file = c.directory/'clanbattle.json'
                    config = await c.clan.load_config(file)
                    if change == 'coverage':config['record_coverage']['complete'] = False
                    else:config['record_coverage']['through'] += 1
                    await c.clan.write_config(file, config)
                async with c.sessions() as session:
                    row = (await session.execute(select(Record).where(Record.id == 3))).scalar_one()
                    if change == 'peer':row.damage += 1
                    elif change == 'insert':
                        values = {col.name:getattr(row, col.name) for col in Record.__table__.columns if col.name != 'id'}
                        values.update(battle_log_id=104, time=row.time+1)
                        session.add(Record(**values))
                    elif change in ('report_selection', 'heartbeat'):
                        if change == 'heartbeat':row = (await session.execute(select(Record).where(Record.id == 1))).scalar_one()
                        row.settlement = {**row.settlement, 'report':{**row.settlement['report'], 'observed_at':30}}
                    await session.commit()
        await asyncio.wait_for(collect(), 5)
    finally:
        release.set()
        response = await pending
    assert response.status_code == (200 if change == 'heartbeat' else 409), response.text
    async with c.sessions() as session:
        row = (await session.execute(select(Record).where(Record.id == 2))).scalar_one()
        assert len(row.settlement.get('correction_history', [])) == (1 if change == 'heartbeat' else 0)


async def test_cancelled_correction_never_saves_or_releases_a_running_worker_slot(editors, monkeypatch):
    import asyncio, threading
    from sqlalchemy import select
    from src.plugins.priconne.orm.models import Record
    c = editors
    dao = c.sql.RecordDao(789, c.period)
    preview = await dao.correct_record(2, .5, source=1, reason='核对来源')
    monkeypatch.setattr(c.sql, '_correction_workers', asyncio.Semaphore(1))
    entered, release, second = threading.Event(), threading.Event(), threading.Event()
    prepare = c.sql._prepare_correction
    def pause(*args):
        result = prepare(*args)
        if not entered.is_set():
            entered.set()
            assert release.wait(10)
        else:second.set()
        return result
    monkeypatch.setattr(c.sql, '_prepare_correction', pause)
    pending = asyncio.create_task(dao.correct_record(2, .5, source=1, reason='核对来源', expected=preview['version'], commit=True))
    follower = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        pending.cancel();await asyncio.sleep(0)
        follower = asyncio.create_task(dao.correct_record(2, .5, source=1, reason='核对来源'))
        await asyncio.sleep(0)
        assert not pending.done() and not second.is_set()
        async with c.sql.group_write_lock(789):
            async with c.sessions() as session:
                row = (await session.execute(select(Record).where(Record.id == 2))).scalar_one()
                assert not row.settlement.get('correction_history')
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):await pending
        if follower is not None:assert (await follower)['saved'] is False
    assert second.is_set()
    async with c.sessions() as session:
        row = (await session.execute(select(Record).where(Record.id == 2))).scalar_one()
        assert not row.settlement.get('correction_history')


@pytest.mark.parametrize('boundary', ['game_day', 'end'])
async def test_people_snapshot_keeps_capture_time_and_releases_group_lock(editors, monkeypatch, boundary):
    import asyncio, threading
    from src.plugins.priconne.clanbattle import service
    c = editors;c.login(456)
    cutoff = c.period.start+86400 if boundary == 'game_day' else c.period.end
    clock = SimpleNamespace(now=cutoff-1)
    monkeypatch.setattr(service, 'time', SimpleNamespace(time=lambda:clock.now))
    entered, release = threading.Event(), threading.Event()
    build = service._people_snapshot
    def pause(*args):
        entered.set()
        assert release.wait(10)
        return build(*args)
    monkeypatch.setattr(service, '_people_snapshot', pause)
    pending = asyncio.create_task(c.client.get('/manage/api/clanbattle/people'))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        async def bind():
            return await service.change_member_link(c.web.get_bot('10000'),789,'123','123',actor='456',admin=True)
        await asyncio.wait_for(bind(), 5)
        clock.now = cutoff+1
    finally:
        release.set()
        response = await pending
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['freshness']['as_of'] == cutoff-1 and data['freshness']['valid_until'] == cutoff
    assert data['freshness']['game_day'] == c.sql.game_day_start(cutoff-1)
    assert next(row for row in data['items'] if row['pcrid']=='123')['qq'] == []
    assert next(row for row in (await c.client.get('/manage/api/clanbattle/people')).json()['items'] if row['pcrid']=='123')['qq'] == ['123']


async def test_should_join_official_registrations_to_the_roster_and_reject_premerge_cleanup(editors):
    from src import platform_identity as ids
    from src.qq_identity import OfficialIdentity
    from src.plugins.priconne.clanbattle import ownership
    c = editors
    c.login(456)
    who = OfficialIdentity("app", "member-A", "room-A")
    async with c.sessions.begin() as db:
        group = await ownership.import_group(db, 789, c.path)
        key = ids.ProviderKey.official(who, "user")
        native = await ids.resolve(db, key)
        await ownership.register_game_member(db, group, native, "123", 42)
    await c.sql.SubscribeDao(group).add_subscribe(native, 3, 30, "原生预约")
    url = "/manage/api/clanbattle/"
    original = (await c.client.get(url + "people")).json()["items"]
    existing = next(e for row in original for e in row["registrations"] if e["text"] == "等待确认")
    before = dict(kind="apply", id=existing["id"], expected=existing["expected"], period_id=42)

    # 两端都已登记后确认同一人，保留两笔归属与当前版本。
    async with c.sessions.begin() as db:
        await ids.merge_verified(db, ids.ProviderKey.onebot("user", "123"), key)
    rows = (await c.client.get(url + "people")).json()["items"]
    queue = (await c.client.get(url + "queues")).json()
    stale = await c.client.post(url + "queues/delete", json=before)
    c.roles[456] = "member"
    denied = await c.client.post(url + "queues/delete", json=before)

    first = next(row for row in original if row["pcrid"] == "123")
    assert first["state"] == "bound" and first["qq"] == []
    assert [(e["user_uuid"], e["display_name"], e["qq"]) for e in first["registrations"]] == [(native, "成员甲", None)]
    member = next(row for row in rows if row["pcrid"] == "123")
    assert member["qq"] == ["123"]
    assert {e["text"] for e in member["registrations"]} == {"等待确认", "原生预约"}
    assert {(e["user_uuid"], e["display_name"], e["qq"]) for e in queue["items"]} == {(native, "成员甲", "123")}
    assert (stale.status_code, denied.status_code) == (409, 403)
    c.roles[456] = "admin"
    version = (await c.client.get(url + "people")).json()["version"]
    assert (await c.client.post(url + "people/link", json=dict(period_id=42, expected=version, qq=native, uid=None))).status_code == 422
    unlinked = await c.client.post(url + "people/link", json=dict(period_id=42, expected=version, user_uuid=native, uid=None))
    assert unlinked.status_code == 200
    refreshed = (await c.client.get(url + "people")).json()["items"]
    assert next(row for row in refreshed if row["pcrid"] == "123")["state"] == "unbound"
    current = next(e for e in member["registrations"] if e["id"] == existing["id"] and e["kind"] == "apply")
    assert (await c.client.post(url + "queues/delete", json={**before, "expected": current["expected"]})).status_code == 200
    assert await c.sql.SubscribeDao(group).get_subscriber(3) == [(native, 30, "原生预约")]


@pytest.mark.parametrize("change", ["stopped", "period_changed"])
async def test_should_hide_web_status_counts_when_monitor_changes_during_record_read(live_editors, monkeypatch, change):
    c = live_editors
    fetch = c.sql.RecordDao.get_report_records
    async def read(dao, *args):
        rows = await fetch(dao, *args)
        if change == "stopped":
            c.clan.clanbattle_info[789].loop_check = False
        else:
            path = c.directory / "clanbattle.json"
            config = await c.clan.load_config(path)
            config["clan_battle_id"] = c.period.id + 1
            await c.clan.write_config(path, config)
        return rows
    monkeypatch.setattr(c.sql.RecordDao, "get_report_records", read)

    reply = await c.client.get("/manage/api/clanbattle/status")

    assert reply.status_code == 200
    bosses = next(section[2] for section in reply.json()["report"]["sections"] if section[0] == "五王进度")
    assert [(row[2], row[4], row[5]) for row in bosses] == [("历史快照", "未知", "未知")] * 5


async def test_should_use_the_same_push_settings_for_a_group_number_and_its_uuid(editors):
    from src.plugins.priconne.clanbattle.service import battle_group
    c = editors
    c.login(456, group=None)
    room = await battle_group(789)
    path = "/manage/api/clanbattle/settings"
    original = (await c.client.get(path, params={"group": "789"})).json()["settings"]
    first = await c.client.post(path, params={"group": "789"}, json={"expected": original, "changes": {"broadcast": False}})
    assert first.status_code == 200

    by_uuid = await c.client.get(path, params={"group": room})

    assert by_uuid.json()["settings"] == {"broadcast": False, "rankline": False}
    changed = await c.client.post(path, params={"group": room}, json={"expected": by_uuid.json()["settings"], "changes": {"rankline": True}})
    assert changed.status_code == 200
    assert (await c.client.get(path, params={"group": "789"})).json()["settings"] == {"broadcast": False, "rankline": True}


async def test_should_display_only_current_official_group_names_in_the_web_queue(editors, seeded_song_db, qq_transport, monkeypatch):
    from src import platform_identity as ids, qq_identity as proof
    from src.plugins.platform_adapter import identity
    from src.plugins.priconne.clanbattle import service
    c = editors
    bot, _ = qq_transport
    await proof.GroupBinding.create(legacy_group="789", app_id=bot.self_id, group_openid="current", delivery="qq")
    await proof.UserBinding.create(app_id=bot.self_id, room="current", openid="admin", qq="456", source="manual")
    monkeypatch.setattr(identity, "get_session", c.sessions)
    monkeypatch.setattr(c.web, "get_bot", lambda _: bot)
    async def state(self, *, group_id):
        assert group_id == "current"
    async def profile(self, *, group_openid, member_openid):
        assert group_openid == "current" and member_openid in {"admin", "same"}
        return SimpleNamespace(member_openid=member_openid, bot=False, username="本群名片", member_role="admin")
    monkeypatch.setattr(type(bot), "get_group_bot_state", state, raising=False)
    monkeypatch.setattr(type(bot), "get_group_member", profile, raising=False)
    group = await service.battle_group(789)
    async with c.sessions.begin() as db:
        participants = [await ids.resolve(db, ids.ProviderKey.official(proof.OfficialIdentity(app, "same", room), "user"))
                        for app, room in [(bot.self_id, "current"), (bot.self_id, "foreign"), ("other-app", "current")]]
    for index, user in enumerate(participants):
        await c.sql.SubscribeDao(group).add_subscribe(user, 1, 0, str(index))
    session = c.portal.sessions.issue(platform_id="private", legacy_qq="456", adapter="qq", label="测试",
                                      bot_id=bot.self_id, group_id=789)
    c.client.headers["Authorization"] = "Bearer " + session.key

    reply = await c.client.get("/manage/api/clanbattle/queues")

    assert reply.status_code == 200
    assert {e["user_uuid"]: (e["display_name"], e["qq"]) for e in reply.json()["items"] if e["kind"] == "subscribe"} == {
        participants[0]: ("本群名片", None), participants[1]: ("群成员", None), participants[2]: ("群成员", None)}


async def test_should_keep_disputed_knives_visible_and_label_only_applications(live_editors):
    from src.plugins.priconne.clanbattle.reports import encode_declaration
    from src.plugins.priconne.orm.models import Apply, Tree
    c = live_editors
    claim = dict(event=42, lap=39, hp=500000000, kind="full", seconds=90, damage=1000000, note="第一端")
    first = encode_declaration(claim)
    second = encode_declaration({**claim, "damage": 2000000, "note": "第二端"})
    async with c.sessions.begin() as db:
        owner = await queue_owners(db, 789, 123)
        second_owner = await queue_owners(db, 789, 456)
        db.add_all([Apply(**owner, boss=1, time=c.now-20, text=text) for text in (first, second)])
        # 同时粘贴在申请和挂树里的同一条留言，只在申请上显示伤害申报状态。
        db.add_all([model(**second_owner, boss=1, time=c.now-20, text=first) for model in (Apply, Tree)])

    reply = await c.client.get("/manage/api/clanbattle/queues")

    assert reply.status_code == 200
    items = reply.json()["items"]
    assert {e["text"] for e in items if e["qq"] == "123" and "待核验" in e["status"]} == {first, second}
    assert {(e["kind"], e["status"]) for e in items if e["qq"] == "456"} == {("tree", ""), ("apply", "有挂树登记，需确认")}


async def test_management_alias_requires_capability_and_never_opens_permissions(
    console,
    seeded_song_db,
    uuid_storage,
):
    from src.plugins.permission_admin import store
    from src.plugins.platform_adapter import identity

    # Arrange
    c = console
    async with uuid_storage.begin() as db:
        subject = await identity.verified_user(db, number="123")
    member = c.portal.sessions.issue(
        platform_id="123",
        adapter="onebot",
        label="成员123",
        bot_id="10000",
        subject=subject,
        legacy_qq="123",
    )
    c.client.headers["Authorization"] = f"Bearer {member.key}"

    # Act / Assert: no capability means no module access.
    denied = await c.client.get("/manage/api/aliases/games")
    assert denied.status_code == 403

    # Arrange: grant the explicit review capability in the identity database.
    async with uuid_storage.begin() as db:
        await store.set_capability(db, "aliases.review", subject, enabled=True)

    # Act / Assert: aliases opens, but the superuser-only permissions module stays closed.
    allowed = await c.client.get("/manage/api/aliases/games")
    assert allowed.status_code == 200, allowed.text
    assert "maimai" in allowed.json()
    assert (await c.client.get("/manage/api/permissions/overview")).status_code == 403


async def test_management_clanbattle_requires_membership_or_capability(console, monkeypatch):
    # Arrange
    c = console
    monkeypatch.setattr(c.clan, "run_group", {789: {}, 790: {}})
    monkeypatch.setattr(c.clan, "clanbattle_info", {})

    # Act / Assert: an outsider sees no clanbattle module or groups.
    outsider = c.login(111, None)
    outsider_me = await c.client.get("/manage/api/me")
    assert outsider_me.status_code == 200
    assert "clanbattle" not in {module["id"] for module in outsider_me.json()["modules"]}
    outsider_permissions = await c.portal.resolve_member_permissions(outsider)
    assert "clanbattle" not in outsider_permissions["modules"]
    assert outsider_permissions["clanbattle_groups"] == []

    # Arrange: a plain member of group 789, while the bot is not in group 790.
    member = c.login(123, None)

    # Act / Assert: membership alone exposes only the group the member belongs to.
    member_me = await c.client.get("/manage/api/me")
    assert member_me.status_code == 200
    assert "clanbattle" in {module["id"] for module in member_me.json()["modules"]}
    member_permissions = await c.portal.resolve_member_permissions(member)
    assert "clanbattle" in member_permissions["modules"]
    assert member_permissions["clanbattle_groups"] == [
        {"id": "789", "label": "789", "editable": False}
    ]


async def test_management_permissions_is_superuser_only_and_mutates_rules(
    console,
    uuid_storage,
    monkeypatch,
):
    from src.plugins.management import permissions_adapter
    from src.plugins.permission_admin.core import PermissionManager
    from src.plugins.platform_adapter import identity

    # Arrange
    c = console
    monkeypatch.setattr(permissions_adapter, "store_ready", lambda: True)
    monkeypatch.setattr(PermissionManager, "_persist_to_disk", lambda self: None)
    monkeypatch.setattr(c.permission, "_capabilities", {})
    monkeypatch.setattr(c.permission, "_global_whitelist", set())
    async with uuid_storage.begin() as db:
        target_subject = await identity.verified_user(db, number="123")

    # Act / Assert: a non-superuser cannot enter the module.
    c.login(123, None)
    assert (await c.client.get("/manage/api/permissions/overview")).status_code == 403

    # Arrange: switch to the configured superuser.
    c.login(999, None)
    overview = await c.client.get("/manage/api/permissions/overview")
    assert overview.status_code == 200, overview.text
    assert overview.json()["known_capabilities"] == list(
        permissions_adapter.KNOWN_CAPABILITIES
    )

    # Act: grant and revoke a capability, then verify both the overview and memory manager.
    grant = await c.client.post(
        "/manage/api/permissions/capabilities/grant",
        json={"capability": "aliases.review", "target": "123"},
    )
    assert grant.status_code == 200 and grant.json() == {"ok": True}
    overview = (await c.client.get("/manage/api/permissions/overview")).json()
    capabilities = {
        item["capability"]: item["targets"] for item in overview["capabilities"]
    }
    assert capabilities["aliases.review"] == [
        {
            "id": "123",
            "subject_uuid": target_subject,
            "legacy_qq": "123",
        }
    ]
    assert c.permission.has_capability(123, "aliases.review")

    revoke = await c.client.post(
        "/manage/api/permissions/capabilities/revoke",
        json={"capability": "aliases.review", "target": "123"},
    )
    assert revoke.status_code == 200 and revoke.json() == {"ok": True}
    overview = (await c.client.get("/manage/api/permissions/overview")).json()
    assert "aliases.review" not in {
        item["capability"] for item in overview["capabilities"]
    }
    assert not c.permission.has_capability(123, "aliases.review")

    # Act: add/remove a global blacklist entry.
    blacklist = await c.client.post(
        "/manage/api/permissions/global/blacklist",
        json={"target": "123", "enabled": True},
    )
    assert blacklist.status_code == 200 and blacklist.json() == {"ok": True}
    overview = (await c.client.get("/manage/api/permissions/overview")).json()
    assert overview["global"]["blacklist"] == [
        {
            "id": "123",
            "subject_uuid": target_subject,
            "legacy_qq": "123",
        }
    ]
    unblacklist = await c.client.post(
        "/manage/api/permissions/global/blacklist",
        json={"target": "123", "enabled": False},
    )
    assert unblacklist.status_code == 200 and unblacklist.json() == {"ok": True}
    overview = (await c.client.get("/manage/api/permissions/overview")).json()
    assert overview["global"]["blacklist"] == []

    # Act: block/unblock a plugin in one group.
    blocked = await c.client.post(
        "/manage/api/permissions/plugins/group",
        json={"plugin": "priconne", "group": "789", "blocked": True},
    )
    assert blocked.status_code == 200 and blocked.json() == {"ok": True}
    overview = (await c.client.get("/manage/api/permissions/overview")).json()
    plugin = next(item for item in overview["plugins"] if item["id"] == "priconne")
    assert plugin["blocked_groups"] == ["789"]
    unblocked = await c.client.post(
        "/manage/api/permissions/plugins/group",
        json={"plugin": "priconne", "group": "789", "blocked": False},
    )
    assert unblocked.status_code == 200 and unblocked.json() == {"ok": True}
    overview = (await c.client.get("/manage/api/permissions/overview")).json()
    assert all(
        "789" not in item["blocked_groups"]
        for item in overview["plugins"]
    )


async def test_aliases_subpage_capabilities_isolate_submit_review_and_manage(
    console, seeded_song_db, tmp_path, monkeypatch
):
    from arcade_helper.storage.tortoise.catalog_models import GameSong
    from src.plugins.chiffon_bot.app.web import _register_management
    from src.plugins.chiffon_bot.app.web.alias_portal import AliasPortal
    from src.plugins.chiffon_bot.app.web.session import EditorSessions
    from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client
    from src.plugins import chiffon_bot

    c = console
    alias_sessions = EditorSessions(superusers=lambda: {"999"})
    alias_portal = AliasPortal(lxns_client, alias_sessions)
    monkeypatch.setattr(chiffon_bot, "alias_portal", alias_portal)
    _register_management(alias_portal)

    try:
        # 1. User 401 with only aliases.submit: can access /me & submit, cannot access review queue or candidates/imports.
        c.permission.grant_capability("aliases.submit", 401)
        c.login(401)
        me_submit = await c.client.get("/manage/api/aliases/me")
        assert me_submit.status_code == 200
        assert me_submit.json()["can_review"] is False
        assert me_submit.json()["can_manage"] is False
        assert (
            await c.client.get("/manage/api/aliases/requests", params={"mine": "false"})
        ).status_code == 403
        assert (await c.client.get("/manage/api/aliases/candidates")).status_code == 403
        assert (await c.client.get("/manage/api/aliases/imports")).status_code == 403

        # 2. User 402 with aliases.review: can open review queue, still blocked from candidates/imports (manage).
        c.permission.grant_capability("aliases.review", 402)
        c.login(402)
        me_review = await c.client.get("/manage/api/aliases/me")
        assert me_review.status_code == 200
        assert me_review.json()["can_review"] is True
        assert me_review.json()["can_manage"] is False
        assert (
            await c.client.get("/manage/api/aliases/requests", params={"mine": "false"})
        ).status_code == 200
        assert (await c.client.get("/manage/api/aliases/candidates")).status_code == 403
        assert (await c.client.get("/manage/api/aliases/imports")).status_code == 403

        # 3. User 403 with aliases.manage: can access both review queue and manage subpages (candidates/imports).
        c.permission.grant_capability("aliases.manage", 403)
        c.login(403)
        me_manage = await c.client.get("/manage/api/aliases/me")
        assert me_manage.status_code == 200
        assert me_manage.json()["can_review"] is True
        assert me_manage.json()["can_manage"] is True
        assert (
            await c.client.get("/manage/api/aliases/requests", params={"mine": "false"})
        ).status_code == 200
        assert (await c.client.get("/manage/api/aliases/candidates")).status_code == 200
        assert (await c.client.get("/manage/api/aliases/imports")).status_code == 200
    finally:
        await alias_portal.close()


async def test_official_qq_clanbattle_discovers_openid_groups_and_accepts_openid_query(
    console,
    uuid_storage,
    monkeypatch,
):
    import json
    from src.plugins.platform_adapter import identity
    from src.plugins.priconne.clanbattle import service
    from src.qq_identity import OfficialIdentity

    # Arrange: official QQ group & user stored via canonical identity (ProviderAlias).
    c = console
    app_id = "102000001"
    user_openid = "A1B2C3D4E5F60718293A4B5C6D7E8F90"
    group_openid = "11223344556677889900AABBCCDDEEFF"
    other_group_openid = "FFEEDDCCBBAA00998877665544332211"

    async with uuid_storage.begin() as db:
        user_subject = await identity.verified_user(
            db, who=OfficialIdentity(app_id, user_openid)
        )
        group_subject = await identity.verified_group(
            db, who=OfficialIdentity(app_id, "", group_openid)
        )
        await identity.verified_group(
            db, who=OfficialIdentity(app_id, "", other_group_openid)
        )

    # Write a clanbattle.json with clan_name under the canonical group UUID.
    group_dir = c.path / group_subject
    group_dir.mkdir(parents=True, exist_ok=True)
    (group_dir / "clanbattle.json").write_text(
        json.dumps({"clan_battle_id": 42, "clan_name": "美食殿堂"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(c.clan, "run_group", {})
    monkeypatch.setattr(c.clan, "clanbattle_info", {})

    class OfficialBot:
        self_id = app_id

        async def get_group_bot_state(self, *, group_id):
            if group_id not in {group_openid, other_group_openid}:
                raise ValueError("bot not in group")
            return {"status": 1}

        async def get_group_info(self, *, group_id):
            if group_id == group_openid:
                return {"group_name": "公主连结官方群"}
            return {"group_name": "其他群"}

        async def get_group_member(self, *, group_openid: str, member_openid: str):
            if group_openid == "11223344556677889900AABBCCDDEEFF" and member_openid == user_openid:
                return SimpleNamespace(
                    member_openid=user_openid,
                    bot=False,
                    username="佑树",
                    member_role="admin",
                )
            raise ValueError("not a member")

    monkeypatch.setattr(c.web, "get_bot", lambda bot_id: OfficialBot())

    async def fake_query_report(bot, gid, path, *, group_number=None):
        assert gid == group_subject
        assert path == "status"
        return {
            "title": "会战状态",
            "metadata": "",
            "cards": [[30, "今日已出"]],
            "sections": [],
        }

    monkeypatch.setattr(c.web, "query_report", fake_query_report)
    monkeypatch.setattr(c.web, "battle_group", lambda gid: _async_return(gid))

    member = c.portal.sessions.issue(
        platform_id=user_openid,
        adapter="qq",
        label="佑树",
        bot_id=app_id,
        group_id=None,
        subject=user_subject,
    )
    c.client.headers["Authorization"] = f"Bearer {member.key}"

    # Act 1: discover accessible groups without needing numeric QQ group IDs.
    groups_resp = await c.client.get("/manage/api/clanbattle/groups")

    # Assert 1: returns only the authorized official group with readable label & OpenID metadata.
    assert groups_resp.status_code == 200, groups_resp.text
    groups = groups_resp.json()["groups"]
    assert len(groups) == 1
    entry = groups[0]
    assert entry["id"] == group_subject
    assert entry["group_openid"] == group_openid
    assert entry["editable"] is True
    assert "美食殿堂" in entry["label"] or "公主连结官方群" in entry["label"]

    # Act 2: query clanbattle status directly using group_openid.
    status_resp = await c.client.get(
        "/manage/api/clanbattle/status", params={"group": group_openid}
    )

    # Assert 2: group_openid resolves cleanly instead of 422.
    assert status_resp.status_code == 200, status_resp.text
    assert status_resp.json()["report"]["title"] == "会战状态"

    # Act 3: unmapped OpenID is denied (fail-closed) and malformed ID returns 422.
    unmapped = await c.client.get(
        "/manage/api/clanbattle/status",
        params={"group": "00000000000000000000000000000000"},
    )
    assert unmapped.status_code == 403
    malformed = await c.client.get(
        "/manage/api/clanbattle/status",
        params={"group": "not valid!!!"},
    )
    assert malformed.status_code == 422


async def _async_return(value):
    return value


async def test_management_relay_health_endpoint_reports_ok_and_bot_status():
    from scripts.management_relay import create_app

    # Arrange
    app = create_app(token="a" * 32, public_url="http://127.0.0.1")

    # Act
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        resp = await client.get("/manage/api/health")

    # Assert
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["bot_online"] is False
    assert body["uplink"]["connected"] is False


async def test_clanbattle_excludes_unrelated_official_groups_and_supports_onebot_cross_adapter_and_offline_admin(
    console,
    uuid_storage,
    monkeypatch,
):
    import json
    from src.plugins.permission_admin import store
    from src.plugins.platform_adapter import identity
    from src.qq_identity import OfficialIdentity

    # Arrange:
    # - Official QQ group XIC only has tournament.view (NOT a clanbattle group).
    # - OneBot group 789686405 has group capability clanbattle.view.
    # - OneBot group 888888 has clanbattle.json, but user is NOT a member of 888888.
    c = console
    app_id = "102000002"
    user_openid = "A0B1C2D3E4F5061728394A5B6C7D8E9F"
    xic_openid = "656A41777DF1037BD7C2D409258AEBD0"
    user_qq = "246810"
    onebot_gid = 789686405
    other_gid = 888888

    async with uuid_storage.begin() as db:
        user_subject = await identity.verified_user(
            db, who=OfficialIdentity(app_id, user_openid)
        )
        xic_subject = await identity.verified_group(
            db, who=OfficialIdentity(app_id, "", xic_openid)
        )
        onebot_subject = await identity.verified_group(db, number=str(onebot_gid))
        await store.set_group_capability(db, "tournament.view", xic_subject, enabled=True)
        await store.set_group_capability(db, "clanbattle.view", onebot_subject, enabled=True)

    other_dir = c.path / str(other_gid)
    other_dir.mkdir(parents=True, exist_ok=True)
    (other_dir / "clanbattle.json").write_text(
        json.dumps({"clan_battle_id": 42, "clan_name": "其他公会"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(c.clan, "run_group", {})
    monkeypatch.setattr(c.clan, "clanbattle_info", {})

    class FakeQQBot:
        self_id = app_id

        async def get_group_bot_state(self, *, group_id):
            if group_id == xic_openid:
                return {"status": 1}
            raise ValueError("not in group")

        async def get_group_info(self, *, group_id):
            if group_id == xic_openid:
                return {"group_name": "新疆舞萌校际杯（XIC）"}
            return {}

        async def get_group_member(self, *, group_openid: str, member_openid: str):
            if group_openid == xic_openid and member_openid == user_openid:
                return SimpleNamespace(
                    member_openid=user_openid,
                    bot=False,
                    username="测试玩家",
                    member_role="member",
                )
            raise ValueError("not a member")

    class FakeOneBot:
        self_id = "10000"

        async def get_group_info(self, *, group_id):
            if group_id == onebot_gid:
                return {"group_name": "诶嘿-公会战通知群"}
            if group_id == other_gid:
                return {"group_name": "其他公会群"}
            raise ValueError("unknown group")

        async def get_group_member_info(self, *, group_id, user_id, **kwargs):
            if group_id == onebot_gid and user_id in {10000, int(user_qq)}:
                return {"user_id": user_id, "role": "member"}
            if group_id == other_gid and user_id == 10000:
                return {"user_id": user_id, "role": "member"}
            raise ValueError("not a member")

    qq_bot = FakeQQBot()
    onebot_bot = FakeOneBot()
    online_bots: dict[str, object] = {app_id: qq_bot, "10000": onebot_bot}

    monkeypatch.setattr(c.web, "get_bot", lambda bot_id: online_bots[bot_id])
    monkeypatch.setattr(c.web, "_all_bots", lambda: list(online_bots.values()))
    monkeypatch.setattr(c.web, "_is_onebot_bot", lambda bot: isinstance(bot, FakeOneBot))
    monkeypatch.setattr(c.web, "_is_qq_bot", lambda bot: isinstance(bot, FakeQQBot))
    monkeypatch.setattr(c.web, "battle_group", lambda gid: _async_return(gid))

    async def fake_query_report(bot, gid, path, *, group_number=None):
        return {
            "title": "会战状态",
            "metadata": "",
            "cards": [[10, "今日已出"]],
            "sections": [],
        }

    monkeypatch.setattr(c.web, "query_report", fake_query_report)

    # Act 1: Regular Official QQ member with legacy_qq who is in XIC and 789686405.
    regular = c.portal.sessions.issue(
        platform_id=user_openid,
        adapter="qq",
        label="测试玩家",
        bot_id=app_id,
        group_id=None,
        subject=user_subject,
        legacy_qq=user_qq,
    )
    c.client.headers["Authorization"] = f"Bearer {regular.key}"
    resp1 = await c.client.get("/manage/api/clanbattle/groups")

    # Assert 1: Only 789686405 appears (NOT XIC, NOT 888888).
    assert resp1.status_code == 200, resp1.text
    groups1 = resp1.json()["groups"]
    assert [g["id"] for g in groups1] == [str(onebot_gid)]
    assert groups1[0]["label"] == "诶嘿-公会战通知群"
    assert (
        await c.client.get("/manage/api/clanbattle/status", params={"group": str(other_gid)})
    ).status_code == 403

    # Act 2: Disconnect OneBot (no online OneBot at all).
    online_bots.pop("10000")

    # Regular member cannot access pure OneBot group while OneBot is offline (fail-closed).
    resp_offline_member = await c.client.get(
        "/manage/api/clanbattle/status", params={"group": str(onebot_gid)}
    )
    assert resp_offline_member.status_code == 403

    # Superuser on Official QQ CAN still see known clanbattle groups & view status offline,
    # while unknown group 999999 remains rejected with 403.
    monkeypatch.setattr(nonebot.get_driver().config, "superusers", {f"qq:{app_id}:{user_openid}", user_qq})
    resp_offline_admin_groups = await c.client.get("/manage/api/clanbattle/groups")
    assert resp_offline_admin_groups.status_code == 200, resp_offline_admin_groups.text
    admin_group_ids = {g["id"] for g in resp_offline_admin_groups.json()["groups"]}
    assert str(onebot_gid) in admin_group_ids
    assert str(other_gid) in admin_group_ids
    assert xic_subject not in admin_group_ids

    resp_offline_admin_status = await c.client.get(
        "/manage/api/clanbattle/status", params={"group": str(onebot_gid)}
    )
    assert resp_offline_admin_status.status_code == 200, resp_offline_admin_status.text
    assert (
        await c.client.get("/manage/api/clanbattle/status", params={"group": "999999"})
    ).status_code == 403


async def test_permissions_deduplicates_multi_scope_openid_subjects_and_revokes_all(
    console,
    uuid_storage,
    monkeypatch,
):
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.management import permissions_adapter
    from src.plugins.permission_admin import store
    from src.plugins.permission_admin.core import PermissionManager
    from src.qq_identity import OfficialIdentity

    # Arrange: same openid has two distinct Subject UUIDs (group scope + C2C scope).
    c = console
    monkeypatch.setattr(permissions_adapter, "store_ready", lambda: True)
    monkeypatch.setattr(PermissionManager, "_persist_to_disk", lambda self: None)
    monkeypatch.setattr(c.permission, "_capabilities", {})
    app_id = "102000003"
    openid = "F7E7709D5F314034BFA7A59E00060660"

    async with uuid_storage.begin() as db:
        group_subject = await resolve(
            db, ProviderKey.official(OfficialIdentity(app_id, openid, "GROUP_X"), "user")
        )
        c2c_subject = await resolve(
            db, ProviderKey.official(OfficialIdentity(app_id, openid), "user")
        )
        assert group_subject != c2c_subject
        # Pre-existing legacy duplicate grants on both subjects.
        await store.set_capability(db, "aliases.review", group_subject, enabled=True)
        await store.set_capability(db, "aliases.review", c2c_subject, enabled=True)

    c.login(999, None)

    # Act 1: grant tournament.admin by OpenID.
    grant = await c.client.post(
        "/manage/api/permissions/capabilities/grant",
        json={"capability": "tournament.admin", "target": openid},
    )
    assert grant.status_code == 200, grant.text

    # Assert 1: overview deduplicates BOTH pre-existing aliases.review AND new tournament.admin to 1 row each.
    overview = (await c.client.get("/manage/api/permissions/overview")).json()
    caps = {row["capability"]: row["targets"] for row in overview["capabilities"]}
    assert len(caps["tournament.admin"]) == 1
    assert caps["tournament.admin"][0]["id"] == openid
    assert caps["tournament.admin"][0]["subject_uuid"] == c2c_subject
    assert len(caps["aliases.review"]) == 1
    assert caps["aliases.review"][0]["id"] == openid
    assert caps["aliases.review"][0]["subject_uuid"] == c2c_subject

    # Assert 2: new grant only wrote 1 DB row (the canonical C2C subject).
    async with uuid_storage() as db:
        stored = await store.list_capabilities(db)
        assert stored["tournament.admin"] == [c2c_subject]

    # Act 2: revoking legacy duplicated aliases.review clears ALL subjects for that OpenID.
    revoke = await c.client.post(
        "/manage/api/permissions/capabilities/revoke",
        json={"capability": "aliases.review", "target": openid},
    )
    assert revoke.status_code == 200, revoke.text
    async with uuid_storage() as db:
        stored_after = await store.list_capabilities(db)
        assert "aliases.review" not in stored_after


async def test_official_qq_passive_observation_fallback_respects_api_errors_leave_and_ttl(
    console,
    uuid_storage,
    monkeypatch,
):
    import json
    import time
    from unittest.mock import AsyncMock
    from nonebot.adapters.qq import Bot as QQBot
    from nonebot.adapters.qq.exception import ActionFailed
    from nonebot.drivers import Response
    from src import qq_group_members
    from src.plugins.management.portal import member_capabilities
    from src.plugins.permission_admin import store
    from src.plugins.platform_adapter import identity
    from src.qq_identity import OfficialIdentity

    # Arrange: official QQ group with tournament.view + clanbattle.json,
    # and a bot whose /v2/groups/.../members and /bot_state return HTTP 403 (no group-admin API permission).
    c = console
    qq_group_members.clear_cache()
    app_id = "102000099"
    user_openid = "AA11BB22CC33DD44EE55FF6677889900"
    group_openid = "99887766554433221100AABBCCDDEEFF"

    async with uuid_storage.begin() as db:
        user_subject = await identity.verified_user(
            db, who=OfficialIdentity(app_id, user_openid)
        )
        group_subject = await identity.verified_group(
            db, who=OfficialIdentity(app_id, "", group_openid)
        )
        await store.set_group_capability(db, "tournament.view", group_subject, enabled=True)

    group_dir = c.path / group_subject
    group_dir.mkdir(parents=True, exist_ok=True)
    (group_dir / "clanbattle.json").write_text(
        json.dumps({"clan_battle_id": 42, "clan_name": "被动观测测试公会"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(c.clan, "run_group", {})
    monkeypatch.setattr(c.clan, "clanbattle_info", {})

    api_response = {"status": 403, "body": b'{"code":11253,"message":"no permission"}'}

    class RestrictedQQBot(QQBot):
        def __init__(self):
            self.self_id = app_id

        async def get_group_bot_state(self, *, group_id):
            raise ActionFailed(Response(api_response["status"], content=api_response["body"]))

        async def get_group_member(self, *, group_openid: str, member_openid: str):
            raise ActionFailed(Response(api_response["status"], content=api_response["body"]))

    qq_bot = RestrictedQQBot()
    monkeypatch.setattr(nonebot, "get_bots", lambda: {app_id: qq_bot})
    monkeypatch.setattr(c.web, "get_bot", lambda bot_id: qq_bot)
    monkeypatch.setattr(c.web, "battle_group", lambda gid: _async_return(gid))

    async def fake_query_report(bot, gid, path, *, group_number=None):
        return {"title": "会战状态", "metadata": "", "cards": [], "sections": []}

    monkeypatch.setattr(c.web, "query_report", fake_query_report)

    member = c.portal.sessions.issue(
        platform_id=user_openid,
        adapter="qq",
        label="观测成员",
        bot_id=app_id,
        group_id=None,
        subject=user_subject,
    )
    c.client.headers["Authorization"] = f"Bearer {member.key}"

    # Assert 1: before any passive observation, both group capability and clanbattle access are denied.
    assert "tournament.view" not in await member_capabilities(member)
    assert (await c.client.get("/manage/api/clanbattle/status", params={"group": group_openid})).status_code == 403

    # Act 2: passively observe the member chatting in the group.
    now = int(time.time())
    await qq_group_members.record_observed_member(
        app_id, group_openid, user_openid, present=True, nickname="群昵称小雨", now=now
    )

    # Assert 2: 403 API permission denial cleanly falls back to passive observation (read-only).
    assert "tournament.view" in await member_capabilities(member)
    status_resp = await c.client.get("/manage/api/clanbattle/status", params={"group": group_openid})
    assert status_resp.status_code == 200, status_resp.text
    assert status_resp.json()["editable"] is False
    # Write actions MUST remain denied under passive observation.
    write_resp = await c.client.post(
        "/manage/api/clanbattle/settings",
        params={"group": group_openid},
        json={"expected": {"broadcast": True, "rankline": False}, "changes": {"broadcast": False}},
    )
    assert write_resp.status_code == 403
    assert await qq_group_members.observed_member_nicknames(app_id, group_openid, [user_openid]) == {
        user_openid: "群昵称小雨"
    }

    # Assert 3: when QQ API returns 404 (API works, member not found), passive fallback is NOT used.
    api_response.update(status=404, body=b'{"code":11200,"message":"member not found"}')
    assert "tournament.view" not in await member_capabilities(member)
    assert (await c.client.get("/manage/api/clanbattle/status", params={"group": group_openid})).status_code == 403
    api_response.update(status=403, body=b'{"code":11253,"message":"no permission"}')

    # Assert 4: member leave event immediately invalidates passive observation.
    await qq_group_members.record_observed_member(
        app_id, group_openid, user_openid, present=False, now=now + 10, force=True
    )
    assert "tournament.view" not in await member_capabilities(member)
    assert (await c.client.get("/manage/api/clanbattle/status", params={"group": group_openid})).status_code == 403

    # Assert 5: bot removed from group invalidates all observed members of that group.
    await qq_group_members.record_observed_member(
        app_id, group_openid, user_openid, present=True, now=now + 20, force=True
    )
    assert "tournament.view" in await member_capabilities(member)
    await qq_group_members.mark_group_members_absent(app_id, group_openid, now=now + 30)
    assert "tournament.view" not in await member_capabilities(member)

    # Assert 6: expired observation (> 30 days) is rejected.
    await qq_group_members.record_observed_member(
        app_id, group_openid, user_openid, present=True, now=now + 40, force=True
    )
    future = now + 40 + qq_group_members.OBSERVED_MEMBER_TTL_SECONDS + 60
    assert await qq_group_members.is_observed_group_member(app_id, group_openid, user_openid, now=future) is False


async def test_remaining_qq_api_fallbacks_and_clanbattle_group_name_resolution(
    console,
    uuid_storage,
    monkeypatch,
):
    import json
    import time
    from unittest.mock import AsyncMock
    from nonebot.adapters.qq import Bot as QQBot
    from nonebot.adapters.qq.event import InteractionCreateEvent
    from nonebot.adapters.qq.exception import ActionFailed
    from nonebot.drivers import Response
    from src import qq_group_members
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.permission_admin import core as perm_core
    from src.plugins.permission_admin.privilege import PrivilegeLevel
    from src.plugins.platform_adapter.legacy import OfficialGroupMembers
    from src.qq_identity import OfficialIdentity

    # Arrange
    c = console
    qq_group_members.clear_cache()
    app_id = "102000101"
    group_openid = "AA112222333344445555666677778888"
    member_a = "AAAA1111BBBB2222CCCC3333DDDD4444"
    member_b = "EEEE5555FFFF6666AAAA7777BBBB8888"
    now = int(time.time())

    async with uuid_storage.begin() as db:
        user_a_subject = await resolve(
            db, ProviderKey.official(OfficialIdentity(app_id, member_a, group_openid), "user")
        )

    await qq_group_members.record_observed_member(
        app_id, group_openid, member_a, present=True, nickname="成员甲", now=now, force=True
    )
    await qq_group_members.record_observed_member(
        app_id, group_openid, member_b, present=False, nickname="已退群", now=now, force=True
    )

    # 1. list_observed_group_members returns only active members within TTL.
    assert await qq_group_members.list_observed_group_members(app_id, group_openid, now=now) == [member_a]
    assert await qq_group_members.list_observed_group_members(
        app_id, group_openid, now=now + qq_group_members.OBSERVED_MEMBER_TTL_SECONDS + 10
    ) == []

    # 2. OfficialGroupMembers.get_group_member_info falls back to passive observation on 403,
    #    returns role="member" + nickname, and still raises on 404.
    status_box = {"code": 403, "body": b'{"code":11253,"message":"no permission"}'}

    class FakeRestrictedQQ(QQBot):
        def __init__(self):
            self.self_id = app_id
            self.adapter = SimpleNamespace(config=nonebot.get_driver().config)

        async def get_group_member(self, *, group_openid: str, member_openid: str):
            raise ActionFailed(Response(status_box["code"], content=status_box["body"]))

    restricted_bot = FakeRestrictedQQ()
    lookup = OfficialGroupMembers(restricted_bot, group_openid=group_openid)
    info = await lookup.get_group_member_info(group_id=group_openid, user_id=user_a_subject)
    assert info == {
        "user_id": user_a_subject,
        "nickname": "成员甲",
        "card": "",
        "role": "member",
    }

    status_box.update(code=404, body=b'{"code":11200,"message":"not found"}')
    with pytest.raises(ActionFailed):
        await lookup.get_group_member_info(group_id=group_openid, user_id=user_a_subject)
    status_box.update(code=403, body=b'{"code":11253,"message":"no permission"}')

    # 3. permission_admin matcher_event_allowed on InteractionCreateEvent safely returns False on 403.
    interaction = InteractionCreateEvent.model_construct(
        chat_type=1,
        group_openid=group_openid,
        group_member_openid=member_a,
    )

    def admin_handler():
        pass

    fake_matcher = SimpleNamespace(
        plugin_id="test_plugin",
        plugin_name="test_plugin",
        handlers=[SimpleNamespace(call=admin_handler)],
    )
    monkeypatch.setattr(c.permission, "_by_plugin", {})
    c.permission.set_matcher_level("test_plugin", "admin_handler", int(PrivilegeLevel.ADMIN))
    allowed = await perm_core.matcher_event_allowed(fake_matcher, restricted_bot, interaction)
    assert allowed is False

    # 4. Clanbattle accessible_groups resolves real group_name via OneBot get_group_list()
    #    even when get_group_info() is unavailable, preferring group name first in label.
    gid = 789686405
    group_dir = c.path / str(gid)
    group_dir.mkdir(parents=True, exist_ok=True)
    (group_dir / "clanbattle.json").write_text(
        json.dumps({"clan_battle_id": 42, "clan_name": "美食殿堂"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(c.clan, "run_group", {})
    monkeypatch.setattr(c.clan, "clanbattle_info", {})

    class ListOnlyOneBot:
        self_id = "10000"

        async def get_group_list(self):
            return [{"group_id": gid, "group_name": "诶嘿-公会战通知群"}]

        async def get_group_member_info(self, *, group_id, user_id, **kwargs):
            if group_id == gid and user_id in {10000, 123}:
                return {"user_id": user_id, "role": "member"}
            raise ValueError("not a member")

    list_only_bot = ListOnlyOneBot()
    monkeypatch.setattr(c.web, "get_bot", lambda bot_id: list_only_bot)
    monkeypatch.setattr(c.web, "_all_bots", lambda: [list_only_bot])
    monkeypatch.setattr(c.web, "_is_onebot_bot", lambda b: isinstance(b, ListOnlyOneBot))

    c.login(123, None)
    groups_resp = await c.client.get("/manage/api/clanbattle/groups")
    assert groups_resp.status_code == 200, groups_resp.text
    entry = next(g for g in groups_resp.json()["groups"] if g["id"] == str(gid))
    assert entry["name"] == "诶嘿-公会战通知群"
    assert entry["label"] == "诶嘿-公会战通知群 · 美食殿堂"


async def test_clanbattle_db_discovery_bot_state_404_and_unmerged_uuid_group_binding(
    console,
    uuid_storage,
    monkeypatch,
):
    import time
    from unittest.mock import AsyncMock
    from nonebot.adapters.qq import Bot as QQBot
    from nonebot.adapters.qq.exception import ActionFailed
    from nonebot.drivers import Response
    from src import game_account_models, qq_group_members
    from src.platform_identity import ProviderKey, resolve
    from src.plugins.permission_admin import store as perm_store
    from src.plugins.platform_adapter import identity
    from src.plugins.priconne.clanbattle import ownership
    from src.plugins.priconne.clanbattle.period import BattlePeriod
    from src.qq_identity import OfficialIdentity

    from src.plugins.priconne.orm.models import Apply, BattleReminder, Record, SL, Subscribe, Tree

    # Arrange: create battle + game monitor tables on uuid_storage
    c = console
    qq_group_members.clear_cache()
    async with uuid_storage().bind.begin() as conn:
        for table in (
            *ownership.TABLES,
            *game_account_models.TABLES,
            *perm_store.TABLES,
            Record.__table__,
            Apply.__table__,
            Tree.__table__,
            Subscribe.__table__,
            SL.__table__,
            BattleReminder.__table__,
        ):
            await conn.run_sync(table.create, checkfirst=True)

    app_id = "102000202"
    legacy_gid = 789686405
    group_openid = "BB112222333344445555666677778888"
    member_openid = "MEMB1111222233334444555566667777"
    now = int(time.time())
    period = BattlePeriod(42, now - 3600, now + 86400)
    monkeypatch.setattr(c.clan, "get_period", AsyncMock(return_value=period))
    monkeypatch.setattr(c.clan, "run_group", {})
    monkeypatch.setattr(c.clan, "clanbattle_info", {})
    monkeypatch.setattr(c.clan, "clan_path", str(ownership.__file__ and (c.path / "empty_disk")))
    # Use CLANBATTLE_DATA_DIR so ownership.file_target() redirects clanbattle.json to BattleProfile
    from src.plugins.priconne import storage as priconne_storage

    monkeypatch.setattr(c.clan, "clan_path", str(priconne_storage.CLANBATTLE_DATA_DIR))

    # Create TWO unmerged subjects: onebot_room (holds DB GameMonitor + BattleProfile) and qq_room (granted capability)
    async with uuid_storage.begin() as db:
        onebot_room = await resolve(db, ProviderKey.onebot("group", str(legacy_gid)))
        qq_room = await resolve(
            db, ProviderKey.official(OfficialIdentity(app_id, "", group_openid), "group")
        )
        member_subject = await resolve(
            db, ProviderKey.official(OfficialIdentity(app_id, member_openid, group_openid), "user")
        )
        assert onebot_room != qq_room
        db.add(
            ownership.BattleProfile(
                owner=onebot_room,
                config={
                    "clan_battle_id": 42,
                    "clan_name": "破晓之星",
                    "member_by_id": {"10001": "佩可"},
                    "member_updated_at": now,
                },
                imported_number=str(legacy_gid),
            )
        )
        db.add(
            game_account_models.GameMonitor(
                room=onebot_room,
                wanted=True,
                period=42,
                token="tok-live",
                deadline=now + 90,
                reason="",
                snapshot={
                    "time": now,
                    "clan_battle_id": 42,
                    "rank": 88,
                    "bosses": [
                        {
                            "order": i,
                            "lap_num": 12,
                            "stage": "C",
                            "current_hp": 5000000,
                            "max_hp": 10000000,
                            "available": True,
                            "fighter_num": 1 if i == 1 else 0,
                        }
                        for i in range(1, 6)
                    ],
                    "records_synced_at": now,
                    "record_sync_ok": True,
                    "monitor_name": "佩可监控",
                },
            )
        )
        await perm_store.set_group_capability(db, "clanbattle.view", qq_room, enabled=True)

    await qq_group_members.record_observed_member(
        app_id, group_openid, member_openid, present=True, nickname="群友", now=now, force=True
    )

    route = SimpleNamespace(
        app_id=app_id,
        group_openid=group_openid,
        legacy_group=str(legacy_gid),
        delivery="qq",
        effective_delivery="qq",
        official_present=True,
    )
    monkeypatch.setattr("src.qq_identity.store_ready", lambda: True)
    monkeypatch.setattr("src.qq_identity.group_for", AsyncMock(return_value=route))
    monkeypatch.setattr("src.qq_identity.group_by_number", AsyncMock(return_value=route))
    monkeypatch.setattr("src.plugins.platform_adapter.legacy.group_by_number", AsyncMock(return_value=route))
    monkeypatch.setattr(c.web, "store_ready", lambda: True)
    monkeypatch.setattr(c.web, "group_for", AsyncMock(return_value=route))
    monkeypatch.setattr(c.web, "group_by_number", AsyncMock(return_value=route))

    async def _fake_verified_user(session, *, who=None, number=None):
        if who is not None:
            return await resolve(session, ProviderKey.official(who, "user"))
        return await resolve(session, ProviderKey.onebot("user", number))

    monkeypatch.setattr(identity, "verified_user", _fake_verified_user)

    class BotState404QQ(QQBot):
        def __init__(self):
            self.self_id = app_id
            self.adapter = SimpleNamespace(config=nonebot.get_driver().config)

        async def get_group_bot_state(self, *, group_id: str):
            raise ActionFailed(Response(404, content=b'{"code":11200,"message":"api not found"}'))

        async def get_group_member(self, *, group_openid: str, member_openid: str):
            raise ActionFailed(Response(403, content=b'{"code":11253,"message":"no permission"}'))

        async def get_group_info(self, *, group_id: str):
            raise ActionFailed(Response(403, content=b'{"code":11253,"message":"no permission"}'))

    qq_bot = BotState404QQ()
    monkeypatch.setattr(nonebot, "get_bots", lambda: {app_id: qq_bot})
    monkeypatch.setattr(c.web, "get_bot", lambda bot_id: qq_bot)
    monkeypatch.setattr(c.web, "_all_bots", lambda: [qq_bot])
    monkeypatch.setattr(c.web, "_is_qq_bot", lambda b: isinstance(b, BotState404QQ))
    monkeypatch.setattr(c.web, "_is_onebot_bot", lambda b: False)

    member = c.portal.sessions.issue(
        platform_id=member_openid,
        adapter="qq",
        label="群友",
        bot_id=app_id,
        group_id=None,
        subject=member_subject,
        legacy_qq=None,
    )
    c.client.headers["Authorization"] = f"Bearer {member.key}"

    # Act 1: discover groups from DB GameMonitor/BattleProfile, deduplicated across GroupBinding
    groups_resp = await c.client.get("/manage/api/clanbattle/groups")
    # Act 2: fetch status using the previously unmerged qq_room UUID
    status_resp = await c.client.get(
        "/manage/api/clanbattle/status", params={"group": qq_room}
    )

    # Assert
    assert groups_resp.status_code == 200, groups_resp.text
    groups = groups_resp.json()["groups"]
    assert len(groups) == 1
    assert groups[0]["clan_name"] == "破晓之星"
    assert "破晓之星" in groups[0]["label"]

    assert status_resp.status_code == 200, status_resp.text
    report = status_resp.json()["report"]
    cards = dict((label, val) for val, label in report["cards"])
    assert cards["保存排名"] == "88名"
    assert any(title == "五王进度" for title, *_ in report["sections"])

    # Act 2b: once the merged group holds a live lease token (normal ongoing Official QQ monitor),
    # selecting the numeric QQ group id returns online live status even when bot_state returns 404.
    async with uuid_storage.begin() as db:
        monitor_row = await db.get(game_account_models.GameMonitor, qq_room)
        assert monitor_row is not None
        monitor_row.token = "tok-live-merged"
        monitor_row.deadline = now + 90
    live_resp = await c.client.get(
        "/manage/api/clanbattle/status", params={"group": str(legacy_gid)}
    )
    assert live_resp.status_code == 200, live_resp.text
    live_cards = dict((label, val) for val, label in live_resp.json()["report"]["cards"])
    assert live_cards["保存排名"] == "88名"
    assert live_cards["监控状态"] == "在线"

    # Act 3: when bot has left the group (official_present=False), bot_state 404 must be denied
    route.official_present = False
    route.effective_delivery = "qq"
    denied_resp = await c.client.get(
        "/manage/api/clanbattle/status", params={"group": qq_room}
    )
    assert denied_resp.status_code == 403





