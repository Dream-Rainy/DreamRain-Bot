import os
import time
import json
from collections import defaultdict
from .bigfun import get_boss_info,get_record
from ..compat.convert2img import grid2imgb64
from .._pcr_data import CHARA_NAME
from ..util.text2img import image_draw
from ..util.tools import load_config, lap2stage, stage_dict, rate_score, DATA_PATH, boss_max
from ..storage import RUNGROUP_FILE
from .carryover import coverage_complete, game_day_start
from .settlement import attack_counts, format_knife_count, knife_weight, uncertain
try:
    from ..fendao.timeaxis import units2workid
except:
    def units2workid(x): return []

run_path = str(RUNGROUP_FILE)
clan_path = os.path.join(DATA_PATH, 'clanbattle')

def find_item(item_list, id):
    for item in item_list:
        if item["id"] == id:
            return item["stock"]
    else:
        return 0

def float2int(num):
    if num == int(num):
        return int(num)
    else:
        return num

def format_time(time):
    time = int(time)
    time_str = ""
    if hour := time // 3600:
        time_str += f"{hour}小时"
    if minute := time % 3600 // 60:
        time_str += f"{minute}分钟"
    if second := time % 60:
        time_str += f"{second}秒"
    return time_str

def format_bignum(num):
    if num > 10000:
        return f"{num//10000}万"
    return num

def format_precent(num):
    if num < 0.00005:
        return "血皮"
    return f"{num*100:.2f}%"

def historical_boss_status(progress):
    """根据各 boss 累计伤害倒推当前周目与剩余血量。"""
    records = progress["records"]
    total_damage_by_boss = {}
    for record in records:
        boss = int(record["boss"])
        damage = int(record["damage"])
        total_damage_by_boss[boss] = total_damage_by_boss.get(boss, 0) + damage

    if not total_damage_by_boss:
        return ""

    boss_rows = []
    current_laps = []
    for boss in range(1, 6):
        total_damage = total_damage_by_boss.get(boss, 0)
        lap = 1
        remaining = total_damage
        while True:
            max_hp = boss_max[stage_dict[lap2stage(lap)]][boss - 1]
            if remaining < max_hp:
                break
            remaining -= max_hp
            lap += 1
        current_hp = max_hp - remaining
        current_laps.append(lap)
        boss_rows.append(
            f"{lap}周目{boss}王: "
            f"HP: {format_bignum(current_hp)}/{format_bignum(max_hp)} "
            f"{format_precent(current_hp / max_hp)}"
        )

    lap_num = min(current_laps)
    return "当前进度：" + f"{lap2stage(lap_num)}面{stage_dict[lap2stage(lap_num)]}阶段\n" + "\n".join(boss_rows)

def clanbattle_report(info, max_dao):
    player_info = {}
    all_damage = 0
    all_score = 0
    for player in info:
        pcrid = str(player['pcrid'])
        if pcrid not in player_info:
            player_info[pcrid] = {"pcrid":pcrid,"name":player['name'],"knife":0,"damage":0,"score":0,"pending":0,"damage_pending":0,"records":[]}
        player_info[pcrid]["records"].append(player)
        player_info[pcrid]["knife"] += knife_weight(player)
        player_info[pcrid]["pending"] += uncertain(player)
        damage = player.get("effective_damage")
        if damage is None:
            player_info[pcrid]["damage_pending"] += 1
            continue
        player_info[pcrid]["damage"] += damage
        all_damage += damage
        boss_rate = rate_score[lap2stage(player['lap'])][int(player['boss'])-1]
        player_info[pcrid]["score"] += boss_rate * damage
        all_score += boss_rate * damage
    players = []
    for player in player_info.values():
        counts = attack_counts(player["records"])
        players.append((player["pcrid"], player["name"], float2int(player["knife"]), player["damage"],
                        int(player["score"]), player["pending"], player["damage_pending"],
                        counts["equivalent"] if counts else None))
    players.sort(key = lambda x:x[4],reverse=True)
    return players, all_damage, int(all_score)

def day_report(info):
    from .reports import daily_members

    return [(p["pcrid"], p["name"], float2int(p["knife"]), p["pending"], p["knife_bounds"])
            for p in daily_members(info, {})]

async def get_stat(data,group_id):
    from .reports import member_roster

    config_file = os.path.join(clan_path, f'{group_id}',"clanbattle.json")
    config = await load_config(config_file)
    roster = member_roster(config)
    groups = defaultdict(list)
    for uid, name, _, _, bounds in data:
        groups[format_knife_count(bounds)].append(roster.get(uid, name))
    recorded = {player[0] for player in data}
    missing = [name for uid, name in roster.items() if uid not in recorded]
    if missing:
        groups["暂无记录"] = missing
    bounds = [member[4] for member in data]
    total = (sum(pair[0] for pair in bounds), sum(pair[1] for pair in bounds)) if all(bounds) else None
    sections = [f"总计出刀 {format_knife_count(total)}"]
    sections.extend(f"{label}\n" + " | ".join(names) for label, names in groups.items())
    return image_draw("\n\n".join(sections))

async def cuidao(data,group_id):
    from .reports import member_roster

    config_file = os.path.join(clan_path, f'{group_id}',"clanbattle.json")
    config = await load_config(config_file)
    roster = member_roster(config)
    if not roster:
        return "本期名册缺失，请刷新出刀监控。"
    recorded = {uid: bounds for uid, _, _, _, bounds in data}
    day = game_day_start(time.time())
    complete = coverage_complete(config.get("record_coverage"), config.get("clan_battle_id"), day, day)
    unfinished, pending = [], []
    for uid, name in roster.items():
        bounds = recorded.get(uid, (0, 0) if complete else None)
        if bounds is None or bounds[0] < 3 <= bounds[1]:
            pending.append(f"{name}（{format_knife_count(bounds)}）")
        elif bounds[1] < 3:
            unfinished.append(name)
    sections = []
    if unfinished:
        sections.append("按已同步战绩不足三刀\n" + "\n".join(unfinished))
    if pending:
        sections.append("需确认三刀进度\n" + "\n".join(pending))
    return image_draw("\n\n".join(sections)) if sections else "今天所有刀都出啦。下班下班。"

async def get_cbreport(data,total_damage,total_score):
    reply = []
    for index,member in enumerate(data):
        name = member[1]
        knife = format_knife_count(member[7], suffix="")
        damage = member[3]
        score = member[4]
        rate_damage = f"{member[3]/total_damage*100:.2f}%" if total_damage else "—"
        rate_score = f"{member[4]/total_score*100:.2f}%" if total_score else "—"
        reply.append([str(index+1),name,str(knife),str(damage),str(score),str(rate_damage),str(rate_score)])
    img = grid2imgb64(reply,["排名","昵称","推断等效刀数","已核验伤害","已核验分数","伤害占比","分数占比"])
    return img

async def get_kpireport(data):
    return grid2imgb64([[str(index+1),member[1], member[0], str(member[2]), str(member[3])] for index, member in enumerate(data)],["排名","昵称","游戏id","等效出刀", "补正"])

async def get_plyerreport(data):
    reply = []
    days = defaultdict(list)
    for dao in data:
        days[str(dao["pcrid"]), game_day_start(dao["time"])].append(dao)
    labels = {}
    for key, records in days.items():
        counts = attack_counts(records)
        labels[key] = format_knife_count(counts["equivalent"] if counts else None)
    for dao in data:
        time_str = time.strftime("%Y/%m/%d-%H:%M:%S" ,time.localtime(dao["time"]))
        knife = labels[str(dao["pcrid"]), game_day_start(dao["time"])]
        item = {0: "完整刀", 1: "尾刀", .5: "补偿"}.get(dao['flag'], "待核验")
        if uncertain(dao) and item != "待核验":
            item += "（待核验）"
        score = int(rate_score[lap2stage(dao['lap'])][int(dao['boss'])-1] * dao['damage'])
        reply.append([time_str, knife, f"{dao['damage']}", f"{dao['lap']}周目{dao['boss']}王", str(score), item, str(dao["history_id"])])
    img = grid2imgb64(reply[::-1],["日期","当日等效刀数","造成伤害","BOSS", "得分", "类型", "出刀编号"])
    return img

async def bigfun_fix(group_id, db):
    config_file = os.path.join(clan_path, f'{group_id}',"clanbattle.json")
    config = await load_config(config_file)

    if "cookie" not in config:
        raise Exception("请先发送“绑定团队战工具帮助”")
    
    if "member" not in config:
        raise Exception("请先发送“出刀监控”")
    
    cookie = config["cookie"]
    config["boss"] = await get_boss_info(cookie)
    
    with open(config_file, 'w', encoding='utf-8') as f:
        json.dump(config, f, ensure_ascii=False)
    
    result = await get_record(cookie)
    await db.member_check()
    await db.bigfun_check(result)

    return "修正完成，一切都回到了最开始，最本源，最正确的样子"

async def dao_detial(info):
    order = info[1]
    stage = lap2stage(info[0])
    stage_num = stage_dict[stage]
    msg = f"{stage}面{stage_num}阶段，{info[0]}周目，{order}王"
    for i in range(5):
        msg += f"\n{CHARA_NAME[info[i + 3] // 100][0]} 星级:{info[i + 8]} RANK:{info[i + 13]} 专武:{info[i + 23]} 造成伤害:{info[i + 18]}"
    predict_work = await units2workid(info[3:8], stage_num, order)
    msg += "\n可能作业：" + (str(predict_work) if predict_work else "未收录轴")
    return msg

class CancleError(Exception):
    pass
