import os
import re

import numpy as np
from PIL import Image

from .. import chara
from ..storage import ARENA_DIC_FILE


def update_dic():
    nowpath = os.path.abspath(str(chara.ICON_CACHE_DIR))
    dic = {}
    icon_list = []
    for file in os.listdir(nowpath):
        try:
            ret = re.match(r"^(?:icon_unit_)?(\d{6})\.(?:png|webp)$", file)
            icon_id = int(ret.group(1))
            if (1000 <= icon_id // 100 < 1600) or (1700 < icon_id // 100 < 1900):  # is_npc的判定是(1000,1900)
                icon_list.append([file, icon_id])  # 但此处我们需要识别问号（pjjc用），因此设置为[1000, 1900)
        except:
            continue
    msg = [f'共检测到{len(icon_list)}个pcr头像']
    cnt_success = 0
    for file, icon_id in icon_list:
        try:
            img = Image.open(os.path.join(nowpath, file))
            img = img.convert("RGB")
            img = img.resize((128, 128))
            dic[icon_id] = np.array(img)
            cnt_success += 1
        except Exception as e:
            msg.append(f'Warning. 头像{icon_id}加入识别库失败：{e}')
    ARENA_DIC_FILE.parent.mkdir(parents=True, exist_ok=True)
    np.save(ARENA_DIC_FILE, dic)
    if cnt_success:
        msg.append(f'Succeed. 更新成功。共收录{cnt_success}个头像进入识别库')
    return '\n'.join(msg)
