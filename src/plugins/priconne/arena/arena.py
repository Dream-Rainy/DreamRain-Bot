import string
from nonebot import logger
from sqlalchemy import select

from src.platform_identity import active
from src.plugins.platform_adapter import identity

from .. import chara
from .pcrdfans import PCRDSigner
from ..compat import aiorequests
from ..config import config
from ..orm.arena import Homework
from .screenshot import BattleLineup

try:
    import ujson as json
except:
    import json

import asyncio
import time
from os.path import exists
from random import random, choices
from math import log
from asyncio import Lock

from ..storage import ARENA_BUFFER_DIR, ARENA_BUFFER_INDEX_FILE

_gs_data_dir = ARENA_BUFFER_DIR
_gs_data_dir.mkdir(exist_ok=True)
_gs_cache_filepath = ARENA_BUFFER_INDEX_FILE
if not _gs_cache_filepath.exists():
    _gs_cache_filepath.write_text('{}', encoding='utf-8')

querylock = Lock()

bufferpath = str(_gs_cache_filepath)


def _buffer_file(key: str) -> str:
    return str(_gs_data_dir / f"{key}.json")


def __get_auth_key():
    return config.arena_auth_key


def id_list2str(id_list: list) -> str:  # [1001, 1002, 1018, 1052, 1122] -> "10011002101810521122"
    return ''.join([str(x) for x in id_list])


def id_str2list(id_str: str) -> list:  # 20~21位str
    if len(id_str) not in [20, 21]:
        return []
    return [int(id_str[x:x + 4]) for x in range(0, 20, 4)]


def findApproximateTeamResult(id_list):
    if len(id_list) == 4:
        id_list.append(1000)
    if len(id_list) != 5:
        raise
    logger.info(f'查询近似解：{list(sorted(id_list))}')
    buffer = {}
    result = []
    with open(bufferpath, 'r', encoding="utf-8") as fp:
        buffer = json.load(fp)
    for buffer_id_str in buffer:  # "100110021018105211222"
        if len(buffer_id_str) != 21:
            continue
        if buffer_id_str[-1] not in ["1", "2"]:
            continue
        buffer_id_list = id_str2list(buffer_id_str)  # [1001, 1002, 1018, 1052, 1122]
        if len(set(buffer_id_list) & set(id_list)) >= 4:
            pa = _buffer_file(buffer_id_str)
            if exists(pa):
                # logger.info(f'找到近似解：{list(sorted(buffer_id_list))} region={buffer_id_str[-1]}')
                with open(pa, 'r', encoding="utf-8") as fp:
                    result += json.load(fp)

    logger.info(f'    共有{len(result)}条记录')
    render = result2render(result, "approximation", id_list)
    if len(render) > 10:
        render = render[:10]
    return render


def caculateVal(record) -> float:
    up_vote = int(record["up"])
    down_vote = int(record["down"])
    val_1 = up_vote / (down_vote + up_vote + 0.0001) * 2 - 1  # 赞踩比占比 [-1, 1]
    val_2 = log(up_vote + down_vote + 0.01, 100)  # 置信度占比（log(100)）[-1,+inf]
    return val_1 + val_2 + random() / 1000  # 阵容推荐度权值


def _is_abnormal_ratio(up: int, down: int) -> bool:
    """过滤赞踩比异常的结果（如赞1000+但踩也有几百）"""
    if up >= 1000 and down >= 200:
        return True
    if up >= 500 and up > 0 and down / up > 0.3:
        return True
    return False


def _vote_ratio(up: int, down: int) -> float:
    total = up + down
    if total <= 0:
        return 0
    return up / total


def _vote_sort_key(entry):
    up_vote = int(entry["up"])
    down_vote = int(entry["down"])
    return (_vote_ratio(up_vote, down_vote), up_vote + down_vote, up_vote, -down_vote)


def _select_display_results(result):
    result = list(result)
    filtered_result = []
    for entry in result:
        up_vote = int(entry["up"])
        down_vote = int(entry["down"])
        if not _is_abnormal_ratio(up_vote, down_vote):
            filtered_result.append(entry)

    if filtered_result:
        return filtered_result
    return result


def result2render(result, team_type="normal", id_list=[]):
    '''
    team_type:
    "normal":正常查询的阵容
    "approximation":根据近似解推荐的阵容 由id_list字段自动计算uid_4_1 uid_4_2

    "approximation uid_4_1 uid_4_2":根据近似解推荐的阵容 原查询角色uid_4_1 被替换为 近似查询角色uid_4_2 # 本函数不支持
    "frequency":根据频率推荐的阵容 # 本函数不支持
    "youshu":五个佑树 # 本函数不支持
    '''
    render = []
    selected_result = _select_display_results(result)
    selected_result = sorted(selected_result, key=_vote_sort_key, reverse=True)
    for entry in selected_result:
        write_type = team_type
        if team_type == "approximation":
            try:
                entry_id_list = [c["id"] // 100 for c in entry["def"]]
                uid_4_1 = list(set(id_list) - set(entry_id_list))[0]
                uid_4_2 = list(set(entry_id_list) - set(id_list))[0]
                write_type = f'approximation {uid_4_1} {uid_4_2}'
            except:
                pass

        render.append({
            "atk": [chara.fromid(c["id"] // 100, c["star"], c["equip"]) for c in entry["atk"]],
            "up": entry["up"],
            "down": entry["down"],
            "val": caculateVal(entry),
            "team_type": write_type
        })

    return render
    # return [{"atk": [chara.fromid(c["id"] // 100, c["star"], c["equip"]) for c in entry["atk"]], "up": entry["up"], "down": entry["down"], "val": caculateVal(entry), "team_type": team_type} for entry in result]


async def save_homework(group_uuid: str, records: list[BattleLineup]) -> int:
    """Record each distinct lineup and result once, including across protocol deliveries."""
    added = 0
    async with identity.get_session() as db, db.begin():
        room = await active(db, group_uuid, "group")
        for battle in records:
            defense = id_list2str(sorted(battle.defense))
            attack = id_list2str(sorted(battle.attack))
            key = (room, 2, defense, attack, battle.result)
            if await db.get(Homework, key) is None:
                db.add(Homework(group_uuid=room, region=2, defense=defense, attack=attack,
                                result=battle.result, recorded_at=int(time.time())))
                added += 1
    return added


async def _local_wins(group_uuid: str, defense: list[int]):
    async with identity.get_session() as db:
        room = await active(db, group_uuid, "group", lock=False)
        winners = await db.scalars(
            select(Homework.attack).filter_by(group_uuid=room, region=2, result="win",
                                               defense=id_list2str(sorted(defense)))
            .order_by(Homework.recorded_at.desc(), Homework.attack).limit(10)
        )
        return [{"atk": [chara.fromid(unit) for unit in id_str2list(team)],
                 "team_type": "homework", "val": 1.0} for team in winners]


async def do_query(id_list, region=1, try_cnt=1, *, group_uuid=None):
    if len(id_list) < 4 or len(id_list) > 5:
        return []
    if len(id_list) == 4:
        return findApproximateTeamResult(id_list)

    if group_uuid and region in (1, 2):
        saved = await _local_wins(group_uuid, id_list)
        if saved:
            return saved

    defen = id_list
    key = ''.join([str(x) for x in sorted(defen)]) + str(region)
    if try_cnt <= 1:
        print()
    if try_cnt != -1:
        logger.info(f'查询阵容：{key} try_cnt={try_cnt}')
    else:
        logger.info(f'查询阵容：{key} 仅使用缓存')
    value = int(time.time())

    buffer = {}
    with open(bufferpath, 'r', encoding="utf-8") as fp:
        buffer = json.load(fp)

    if (value - buffer.get(key, 0) < 3600 * 24 * 5) and (exists(_buffer_file(key))):  # 5天内查询过 直接返回
        logger.info(f'    存在本服({region})近缓存，直接使用')
        with open(_buffer_file(key), 'r', encoding="utf-8") as fp:
            result = json.load(fp)
    else:
        degrade_result = None
        if try_cnt <= 1:
            if exists(_buffer_file(key)):
                logger.info(f'    存在本服({region})远缓存，作为降级备用')
                with open(_buffer_file(key), 'r', encoding="utf-8") as fp:
                    degrade_result = json.load(fp)
            else:
                logger.info(f'    不存在本服({region})缓存，查找它服缓存')
                query_seq = {
                    1: [2, 4, 3],  # 全服查询顺序为[B,日,台]
                    2: [1, 3, 4],  # B服查询顺序为[全,台,日]
                    3: [1, 2, 4],  # 台服查询顺序为[全,B,日]
                    4: [1, 3, 2]  # 日服查询顺序为[全,台,B]
                }

                query_seq = query_seq.get(region, [])
                for other_region in query_seq:
                    other_key = ''.join([str(x) for x in sorted(defen)]) + str(other_region)
                    if exists(_buffer_file(other_key)):
                        logger.info(f'        存在它服({other_region})缓存，作为降级备用')
                        with open(_buffer_file(other_key), 'r', encoding="utf-8") as fp:
                            degrade_result = json.load(fp)
                        break
                else:
                    logger.info(f'        不存在它服缓存')
        if try_cnt == -1:
            result = degrade_result if degrade_result else []
        else:
            header = {
                "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/78.0.3904.87 Safari/537.36",
                "authorization": __get_auth_key(),
            }
            signer = await PCRDSigner.get_instance()
            payload = await signer.get_sign(id_list, region)
            if not payload:
                # 处理异常：签名获取失败
                raise Exception("签名获取失败")

            query_again = False
            should_sleep = False
            if querylock.locked():
                should_sleep = True  # 旨在不要连续调用api
            async with querylock:
                if should_sleep:
                    await asyncio.sleep(1)
                res = None
                try:
                    resp = await aiorequests.post(
                        "https://api.pcrdfans.com/x/v1/search",
                        headers=header,
                        json=payload,
                        timeout=5,
                    )
                    res = await resp.json()
                    logger.info("    服务器有返回")
                    if res["code"]:
                        logger.info(f'        服务器报错：返回值{res["code"]}')
                        raise Exception()
                    result = res["data"]["result"]
                except:
                    if degrade_result:
                        logger.info("    查询失败，使用缓存")
                        result = degrade_result
                    else:
                        logger.info("    查询失败，查询近似解")
                        return findApproximateTeamResult(id_list)
                else:
                    logger.info(f'    查询成功，共有{len(result)}条结果')
                    if len(result):
                        logger.info("        保存结果至缓存库")
                        buffer[key] = value

                        with open(bufferpath, 'w', encoding="utf-8") as fp:
                            json.dump(buffer, fp, ensure_ascii=False, indent=4)

                        homeworkpath = _buffer_file(key)
                        with open(homeworkpath, 'w', encoding="utf-8") as fp:
                            json.dump(result, fp, ensure_ascii=False, indent=4)
                    else:
                        if degrade_result:
                            logger.info(f'    使用缓存')
                            result = degrade_result
                        else:
                            logger.info(f'    查询近似解')
                            return findApproximateTeamResult(id_list)

            if query_again:
                await asyncio.sleep(1)
                return await do_query(id_list, region, try_cnt + 1, group_uuid=group_uuid)

    render = result2render(result)
    logger.info(f'    共有{len(render)}条结果')
    return render
