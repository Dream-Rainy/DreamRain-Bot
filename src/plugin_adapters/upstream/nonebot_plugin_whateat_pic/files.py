from pathlib import Path
from nonebot.log import logger
from .config import config


def menu_path(img_type: str, name: str) -> Path:
    if img_type not in {"eat", "drink"} or not name or Path(name).name != name or "\\" in name:
        raise ValueError("请输入有效的菜单名称")
    return Path(config.whatpic_res_path) / f"{img_type}_pic" / (name + ".jpg")


def save_pic(img: bytes, img_type: str, name: str) -> None:
    """
    保存图片
    """
    save_path = menu_path(img_type, name)
    if isinstance(img, bytes):
        with open(save_path, "wb") as f:
            f.write(img)
    else:
        logger.error(f"img must be bytes, but got {type(img)}")
        raise TypeError("img must be bytes")


def delete_pic(img_type: str, name: str) -> None:
    """
    删除图片
    """
    delete_path = menu_path(img_type, name)
    if delete_path.exists():
        try:
            delete_path.unlink()
        except OSError as e:
            logger.error(f"Error: {e}")
            raise
    else:
        raise FileNotFoundError(f"{delete_path} not found")
