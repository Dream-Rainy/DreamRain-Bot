"""Identify arena teams and result badges from battle screenshots."""
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re
from typing import Literal

import cv2
import httpx
import numpy as np
from nonebot import logger
from PIL import Image, ImageOps

from .. import chara

_MAX_IMAGE_BYTES = 16 * 1024 * 1024
_MAX_IMAGE_PIXELS = 12_000_000
_LANCZOS = Image.Resampling.LANCZOS
_ICON_NAME = re.compile(r"(?:icon_unit_)?([0-9]{6})\.(?:png|webp)", re.IGNORECASE)
Box = tuple[int, int, int, int]
Result = Literal["win", "loss", "unknown"]


@dataclass(frozen=True)
class BattleLineup:
    attack: tuple[int, ...]
    defense: tuple[int, ...]
    result: Result


@dataclass(frozen=True)
class PortraitMatch:
    icon_id: int
    distance: int
    margin: int

    @property
    def unit(self) -> int:
        return self.icon_id // 100


def _portrait_hash(avatar: np.ndarray) -> np.ndarray:
    # Same comparison area and dHash as the defense-only lookup.
    pixels = np.asarray(Image.fromarray(avatar[25:96, 8:97]).resize((17, 16), _LANCZOS).convert("L"))
    return (pixels[:, :-1] > pixels[:, 1:]).reshape(-1)


class PortraitIndex:
    def __init__(self, icons: dict[int, np.ndarray]):
        self.ids = np.asarray(list(icons), dtype=int)
        self.units = self.ids // 100
        self.hashes = np.stack([_portrait_hash(image) for image in icons.values()]) if icons else None

    def match(self, frame: Image.Image) -> PortraitMatch | None:
        if self.hashes is None:
            return None
        avatar = np.asarray(frame.convert("RGB").resize((128, 128), _LANCZOS))
        distances = np.count_nonzero(self.hashes != _portrait_hash(avatar), axis=1)
        best = int(distances.argmin())
        others = distances[self.units != self.units[best]]
        distance = int(distances[best])
        return PortraitMatch(int(self.ids[best]), distance, int(others.min(initial=256)) - distance)


@lru_cache(maxsize=1)
def _build_portrait_index(cache_revision: tuple[Path, int]) -> PortraitIndex:
    directory, _ = cache_revision
    icons = {}
    for path in sorted(directory.iterdir()):
        match = _ICON_NAME.fullmatch(path.name)
        if match is None:
            continue
        icon_id = int(match[1])
        if icon_id in icons or not 1000 <= icon_id // 100 < 1900:
            continue
        try:
            with Image.open(path) as source:
                icons[icon_id] = np.asarray(source.convert("RGB").resize((128, 128), _LANCZOS))
        except OSError:
            logger.warning(f"竞技场头像缓存无法读取，已跳过 {path.name}")
    return PortraitIndex(icons)


def load_portraits() -> PortraitIndex:
    directory = chara.ICON_CACHE_DIR
    return _build_portrait_index((directory, directory.stat().st_mtime_ns))


def refresh_portraits() -> int:
    _build_portrait_index.cache_clear()
    return len(load_portraits().ids)


async def download_battle_image(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=6, follow_redirects=True) as client:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            content = bytearray()
            async for chunk in response.aiter_bytes():
                if len(content) + len(chunk) > _MAX_IMAGE_BYTES:
                    raise ValueError("图片超过 16 MB")
                content.extend(chunk)
    return bytes(content)


def _portrait_rows(gray: np.ndarray, threshold: int, *, allow_single_team: bool = False) -> list[list[Box]]:
    _, width = gray.shape
    max_width = width * (.24 if allow_single_team else .12)
    contours, _ = cv2.findContours(
        cv2.threshold(gray, threshold, 255, cv2.THRESH_BINARY)[1],
        cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE,
    )
    boxes: list[Box] = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if (max(18, width * .025) <= w <= max_width and .88 <= w / h <= 1.12
                and cv2.contourArea(contour) >= .72 * w * h):
            boxes.append((x, y, w, h))

    rows: list[list[Box]] = []
    for box in sorted(boxes, key=lambda item: -item[2]):
        x, y, w, h = box
        for row in rows:
            first_x, first_y, first_w, first_h = row[0]
            if not (.86 <= w / first_w <= 1.16
                    and abs(y + h / 2 - first_y - first_h / 2) < .25 * first_w):
                continue
            if all(abs(x + w / 2 - other_x - other_w / 2) > .4 * w for other_x, _, other_w, _ in row):
                row.append(box)
            break
        else:
            rows.append([box])

    complete = []
    for row in rows:
        if len(row) != 10 and not (allow_single_team and len(row) == 5):
            continue
        row.sort()
        intervals = [(b[0] - a[0]) / a[2] for a, b in zip(row, row[1:])]
        # A battle row contains five evenly spaced portraits on each side of the VS divider.
        if len(row) == 5 and all(.82 <= gap <= 1.4 for gap in intervals):
            complete.append(row)
        elif len(row) == 10 and 1.5 <= intervals[4] <= 3.0 and all(
            .82 <= gap <= 1.4 for gap in intervals[:4] + intervals[5:]
        ):
            complete.append(row)
    return sorted(complete, key=lambda row: row[0][1])


def _team(image: Image.Image, boxes: list[Box], portraits: PortraitIndex) -> tuple[int, ...]:
    ids = []
    for x, y, w, h in boxes:
        pad = max(1, round(w * .023))
        match = portraits.match(image.crop((x + pad, y + pad, x + w - pad, y + h - pad)))
        if match is None or match.distance > 65 or match.margin < 12 or chara.is_npc(match.unit):
            return ()
        ids.append(match.unit)
    return tuple(ids) if len(set(ids)) == len(boxes) else ()


def _result_badge(hsv: np.ndarray, box: Box) -> Result:
    x, y, w, h = box
    region = hsv[max(0, round(y - .56 * h)):round(y - .04 * h), x:x + w]
    if not region.size:
        return "unknown"
    hue, sat, value = cv2.split(region)
    yellow = ((hue >= 11) & (hue <= 39) & (sat > 110) & (value > 120)).mean()
    blue = ((hue >= 83) & (hue <= 114) & (sat > 70) & (value > 100)).mean()
    if yellow >= .18 and blue < .08:
        return "win"
    if blue >= .18 and yellow < .08:
        return "loss"
    return "unknown"


def _read_image(content: bytes) -> Image.Image:
    with Image.open(BytesIO(content)) as source:
        if source.width * source.height > _MAX_IMAGE_PIXELS:
            raise ValueError("截图分辨率过大")
        return ImageOps.exif_transpose(source).convert("RGB")


def recognize_defenses(content: bytes) -> list[tuple[int, ...]]:
    image = _read_image(content)
    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    rows = max((_portrait_rows(gray, threshold, allow_single_team=True) for threshold in (210, 195, 228)), key=len)
    if not 1 <= len(rows) <= 3:
        return []
    portraits = load_portraits()
    return [team for row in rows if (team := _team(image, row[-5:], portraits))]


def recognize_battle(content: bytes, *, right_attacks: bool = False) -> list[BattleLineup]:
    image = _read_image(content)
    rgb = np.asarray(image)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    rows = max((_portrait_rows(gray, threshold) for threshold in (210, 195, 228)), key=len)
    if not 1 <= len(rows) <= 3:
        return []

    portraits = load_portraits()
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    records = []
    for row in rows:
        attack, defense = (row[5:], row[:5]) if right_attacks else (row[:5], row[5:])
        attack_ids = _team(image, attack, portraits)
        defense_ids = _team(image, defense, portraits)
        if not attack_ids or not defense_ids:
            continue
        result = _result_badge(hsv, attack[0])
        opposite = _result_badge(hsv, defense[0])
        if result == opposite or opposite == "unknown":
            result = "unknown"
        records.append(BattleLineup(attack_ids, defense_ids, result))
    return records
