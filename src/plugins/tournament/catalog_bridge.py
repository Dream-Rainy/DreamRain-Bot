"""Read-only bridge connecting tournament tasks to the existing arcade-helper catalog."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import re
from typing import Any
from urllib.parse import urljoin, urlparse

from .domain.schema import ChartRefSpec, TaskSpec

_MAIMAI_REMOTE_ASSETS_BASE_URL = "https://assets2.lxns.net/maimai"
_DEFAULT_CHUNI_ASSETS_BASE_URL = "https://assets2.lxns.net/chunithm"
_UI_JACKET_RE = re.compile(r"UI_Jacket_(\d+)\.png$", re.IGNORECASE)

_GAME_LABELS: dict[str, str] = {
    "maimai": "舞萌 DX",
    "chunithm": "中二节奏",
    "sdvx": "SOUND VOLTEX",
    "ongeki": "O.N.G.E.K.I.",
    "taiko": "太鼓之达人",
    "iidx": "beatmania IIDX",
    "jubeat": "jubeat",
    "popn": "pop'n music",
    "wacca": "WACCA",
    "nostalgia": "ノスタルジア",
    "gitadora": "GITADORA",
    "polarischord": "ポラリスコード",
    "museca": "MÚSECA",
    "ddr": "DanceDanceRevolution",
    "drs": "DANCERUSH STARDOM",
    "pump": "Pump It Up",
    "arcaea": "Arcaea",
    "phigros": "Phigros",
    "pjsk": "世界计划",
    "rotaeno": "Rotaeno",
}

_SHEET_TYPE_LABELS: dict[str, str] = {
    "dx": "DX",
    "standard": "STD",
    "std": "STD",
    "ultima": "ULTIMA",
    "we": "WE",
    "utage": "宴",
}


@dataclass(frozen=True)
class TaskCatalogMetadata:
    game_code: str
    song_id: str
    title: str
    artist: str
    chart_label: str
    jacket_url: str | None
    lookup_command: str


def game_display_label(game_code: str) -> str:
    code = str(game_code or "").strip().lower()
    display = _GAME_LABELS.get(code)
    return f"{display} ({code})" if display else code


def song_lookup_command(game_code: str, song_id: str | int) -> str:
    code = str(game_code or "").strip().lower()
    sid = str(song_id).strip()
    if code == "maimai":
        return f"/mai.song {sid}"
    if code == "chunithm":
        return f"/chuni.song {sid}"
    return f"/arcade.song {code} {sid}"


def _parse_int_song_id(raw: str | int) -> int | None:
    text = str(raw or "").strip()
    if text.lower().startswith("catalog:"):
        text = text.split(":", 1)[1].strip()
    if not text.isdigit():
        return None
    value = int(text)
    return value if value > 0 else None


def _default_chuni_assets_base() -> str:
    try:
        from src.plugins.chiffon_bot.config import Config
        from nonebot import get_plugin_config

        configured = str(
            getattr(get_plugin_config(Config), "chunithm_assets_base_url", "") or ""
        ).strip()
        if configured:
            return configured.rstrip("/")
    except Exception:
        pass
    return _DEFAULT_CHUNI_ASSETS_BASE_URL


def _needs_cloudfront_cover_path(base_url: str, image_name: str) -> bool:
    parsed = urlparse(base_url)
    host = parsed.hostname or ""
    return (host == "cloudfront.net" or host.endswith(".cloudfront.net")) and "/" not in image_name


def _arcade_image_url(
    game_code: str, image_name: str, sites: list[dict[str, Any]]
) -> str | None:
    for site in sites:
        if not isinstance(site, dict) or site.get("gameCode") != game_code:
            continue
        base_url = str(site.get("dataSourceUrl") or "").rstrip("/")
        if not base_url:
            return None
        image_path = (
            f"img/cover/{image_name}"
            if _needs_cloudfront_cover_path(base_url, image_name)
            else image_name
        )
        return urljoin(f"{base_url}/", image_path.lstrip("/"))
    return None


def resolve_song_jacket_url(
    game_code: str,
    song_id: str | int,
    image_name: str | None,
    *,
    arcade_sites: list[dict[str, Any]] | None = None,
    chunithm_assets_base_url: str | None = None,
    catalog_only: bool = False,
) -> str | None:
    code = str(game_code or "").strip().lower()
    raw = str(image_name or "").strip()
    if raw.startswith(("http://", "https://")):
        return raw

    is_catalog_only = bool(catalog_only) or str(song_id or "").strip().lower().startswith(
        "catalog:"
    )
    if is_catalog_only:
        if raw and arcade_sites:
            return _arcade_image_url(code, raw, arcade_sites)
        return None

    if code == "maimai":
        if raw and not raw.startswith("jacket/") and arcade_sites:
            resolved = _arcade_image_url(code, raw, arcade_sites)
            if resolved:
                return resolved
        match = _UI_JACKET_RE.search(raw) if raw else None
        if match:
            jacket_id = int(match.group(1))
        else:
            parsed = _parse_int_song_id(song_id)
            if parsed is None:
                return None
            jacket_id = parsed % 10000 if parsed > 10000 else parsed
        return f"{_MAIMAI_REMOTE_ASSETS_BASE_URL}/jacket/{jacket_id}.png" if jacket_id > 0 else None

    if code == "chunithm":
        if raw and not raw.startswith("jacket/") and arcade_sites:
            resolved = _arcade_image_url(code, raw, arcade_sites)
            if resolved:
                return resolved
        parsed = _parse_int_song_id(song_id)
        if parsed is None:
            return None
        base = (chunithm_assets_base_url or _default_chuni_assets_base()).rstrip("/")
        return f"{base}/jacket/{parsed}.png"

    if raw and arcade_sites:
        return _arcade_image_url(code, raw, arcade_sites)
    return None


def _extract_internal_level(sheet: Any) -> float | None:
    for attr in ("internal_level_value_new", "internal_level_value", "level_value"):
        value = getattr(sheet, attr, None)
        if value is not None:
            try:
                return round(float(value), 1)
            except (TypeError, ValueError):
                continue
    return None


def build_song_charts(
    game_code: str, song_id: str | int, song_data: Any
) -> list[dict[str, Any]]:
    code = str(game_code or "").strip().lower()
    sid = str(song_id).strip()
    difficulties = getattr(song_data, "difficulties", None) or {}
    charts: list[dict[str, Any]] = []
    for sheet_type, sheets in difficulties.items():
        for idx, sheet in enumerate(sheets or ()):
            chart_type = str(
                getattr(sheet, "type", None) or sheet_type or "standard"
            ).strip().lower()
            difficulty = str(getattr(sheet, "difficulty", "") or "").strip().upper()
            level = str(getattr(sheet, "level", "") or "").strip()
            internal_level = _extract_internal_level(sheet)
            note_designer = str(getattr(sheet, "note_designer", "") or "").strip() or None

            parts: list[str] = []
            type_label = _SHEET_TYPE_LABELS.get(chart_type, chart_type.upper())
            if code in {"maimai", "chunithm"} or chart_type not in {"standard", "std"}:
                if type_label:
                    parts.append(type_label)
            if difficulty:
                parts.append(difficulty)
            if level:
                parts.append(level)
            if internal_level is not None:
                parts.append(f"({internal_level:.1f})")
            label = " ".join(parts) or f"#{idx}"
            charts.append(
                {
                    "chart_type": chart_type,
                    "level_index": idx,
                    "difficulty": difficulty,
                    "level": level,
                    "internal_level": internal_level,
                    "note_designer": note_designer,
                    "label": label,
                    "chart_ref": {
                        "game_code": code,
                        "song_id": sid,
                        "chart_type": chart_type,
                        "level_index": idx,
                    },
                }
            )
    return charts


def _get_lxns_client():
    try:
        from src.plugins.chiffon_bot.integrations.lxns.client import lxns_client

        return lxns_client
    except Exception:
        return None


async def _load_arcade_sites(client: Any) -> list[dict[str, Any]]:
    try:
        sites = await client.data.catalog.arcade_songs.sites()
        return list(sites or [])
    except Exception:
        return []


async def list_catalog_games() -> list[dict[str, str]]:
    try:
        from arcade_helper.storage.tortoise.catalog_models import GameSong

        codes = sorted(
            set(
                await GameSong.filter(active=True).values_list(
                    "game_code", flat=True
                )
            )
        )
    except Exception:
        return []
    priority = {"maimai": 0, "chunithm": 1}
    ordered = sorted(codes, key=lambda code: (priority.get(code, 2), code))
    return [
        {"game_code": code, "label": game_display_label(code)}
        for code in ordered
    ]


async def search_catalog_songs(
    query: str,
    *,
    game_code: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    q = str(query or "").strip()
    if not q:
        return {"items": [], "total": 0}
    gc = str(game_code or "").strip().lower() or None
    clamped = max(1, min(int(limit), 50))
    client = _get_lxns_client()
    if client is None:
        return {"items": [], "total": 0}

    try:
        resolution = await client.catalog.search_all(
            q, game_code=gc, allow_semantic=False
        )
    except Exception:
        return {"items": [], "total": 0}

    hits = list(resolution.candidates)[:clamped]
    if not hits:
        return {
            "items": [],
            "total": 0,
            "inferred_game": resolution.inferred_game,
        }

    try:
        public_ids = await client.catalog.public_song_ids(
            [(c.game_code, c.game_song_id) for c in hits]
        )
    except Exception:
        public_ids = {}

    # Batch hydrate SongData per game_code (distinguishing native CN vs catalog_only songs)
    songs_by_key: dict[tuple[str, str], Any] = {}
    hydrated_fallback: dict[str, list[tuple[str, Any, Any]]] = {}
    for g_code in ("maimai", "chunithm"):
        db_hits = [c for c in hits if c.game_code == g_code]
        if not db_hits:
            continue
        try:
            hydrated = await client.catalog.service.hydrate_candidates(db_hits)
            for row in hydrated:
                song = row.song_data
                sid_key = (
                    f"catalog:{row.song_id}"
                    if getattr(song, "catalog_only", False)
                    else str(row.song_id)
                )
                songs_by_key[(g_code, sid_key)] = song
                hydrated_fallback.setdefault(g_code, []).append((sid_key, row, song))
        except Exception:
            pass

    resolved_sids: dict[tuple[str, int], str] = {}
    for candidate in hits:
        key = (candidate.game_code, candidate.game_song_id)
        if key in public_ids:
            resolved_sids[key] = str(public_ids[key])
            continue
        if candidate.game_code not in {"maimai", "chunithm"}:
            resolved_sids[key] = str(candidate.game_song_id)
            continue
        bucket = hydrated_fallback.get(candidate.game_code, [])
        matched_idx: int | None = None
        for idx, (sid_key, row, song) in enumerate(bucket):
            if getattr(song, "catalog_only", False) and row.song_id == candidate.game_song_id:
                matched_idx = idx
                break
        if matched_idx is None:
            for idx, (sid_key, row, _song) in enumerate(bucket):
                if row.title == candidate.title:
                    matched_idx = idx
                    break
        if matched_idx is not None:
            sid_key, _, _ = bucket.pop(matched_idx)
            resolved_sids[key] = sid_key
        else:
            # Never masquerade internal game_song_id as a native maimai/chunithm song ID.
            resolved_sids[key] = f"catalog:{candidate.game_song_id}"

    generic_by_game: dict[str, list[tuple[str, int]]] = {}
    for candidate in hits:
        if candidate.game_code in {"maimai", "chunithm"}:
            continue
        pub_str = resolved_sids[(candidate.game_code, candidate.game_song_id)]
        generic_by_game.setdefault(candidate.game_code, []).append(
            (pub_str, candidate.game_song_id)
        )

    for g_code, pairs in generic_by_game.items():
        try:
            loaded = await client.catalog.get_songs_by_ids(
                g_code, [lookup_id for _, lookup_id in pairs]
            )
        except Exception:
            loaded = {}
        for pub_str, lookup_id in pairs:
            if lookup_id in loaded:
                songs_by_key[(g_code, pub_str)] = loaded[lookup_id]

    needs_sites = any(
        c.game_code not in {"maimai", "chunithm"}
        or resolved_sids[(c.game_code, c.game_song_id)].startswith("catalog:")
        or bool(
            getattr(
                songs_by_key.get(
                    (c.game_code, resolved_sids[(c.game_code, c.game_song_id)])
                ),
                "catalog_only",
                False,
            )
        )
        for c in hits
    )
    sites = await _load_arcade_sites(client) if needs_sites else []

    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for candidate in hits:
        sid = resolved_sids[(candidate.game_code, candidate.game_song_id)]
        dedupe_key = (candidate.game_code, sid)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        song = songs_by_key.get(dedupe_key)
        title = str(getattr(song, "title", None) or candidate.title)
        artist = str(getattr(song, "artist", "") or "").strip()
        image_name = str(getattr(song, "image_name", "") or "").strip()
        is_catalog_only = bool(getattr(song, "catalog_only", False)) or sid.lower().startswith("catalog:")
        jacket_url = resolve_song_jacket_url(
            candidate.game_code,
            sid,
            image_name,
            arcade_sites=sites,
            catalog_only=is_catalog_only,
        )
        charts = build_song_charts(candidate.game_code, sid, song) if song is not None else []
        items.append(
            {
                "game_code": candidate.game_code,
                "game_label": game_display_label(candidate.game_code),
                "song_id": sid,
                "title": title,
                "artist": artist,
                "jacket_url": jacket_url,
                "lookup_command": song_lookup_command(candidate.game_code, sid),
                "charts": charts,
                "score": round(float(candidate.score), 1),
            }
        )

    return {
        "items": items,
        "total": len(resolution.candidates),
        "inferred_game": resolution.inferred_game,
    }


async def _fetch_songs_for_refs(
    refs: Iterable[ChartRefSpec],
) -> dict[tuple[str, str], tuple[Any, list[dict[str, Any]]]]:
    ref_list = list(refs)
    if not ref_list:
        return {}
    client = _get_lxns_client()
    if client is None:
        return {}

    native_by_game: dict[str, list[tuple[str, int]]] = {}
    catalog_by_game: dict[str, list[tuple[str, int]]] = {}
    for ref in ref_list:
        gc = ref.game_code.strip().lower()
        raw_sid = ref.song_id.strip()
        parsed = _parse_int_song_id(raw_sid)
        if parsed is None:
            continue
        if raw_sid.lower().startswith("catalog:") and gc in {"maimai", "chunithm"}:
            catalog_by_game.setdefault(gc, []).append((raw_sid, parsed))
        else:
            native_by_game.setdefault(gc, []).append((raw_sid, parsed))

    needs_sites = bool(catalog_by_game) or any(
        gc not in {"maimai", "chunithm"} for gc in native_by_game
    )
    sites = await _load_arcade_sites(client) if needs_sites else []

    resolved: dict[tuple[str, str], tuple[Any, list[dict[str, Any]]]] = {}
    for gc, pairs in native_by_game.items():
        try:
            loaded = await client.catalog.get_songs_by_ids(
                gc, [parsed for _, parsed in pairs]
            )
        except Exception:
            loaded = {}
        for raw_sid, parsed in pairs:
            song = loaded.get(parsed)
            if song is not None:
                resolved[(gc, raw_sid)] = (song, sites)

    identities = getattr(client.catalog.service, "identities", None)
    if identities is not None:
        for gc, pairs in catalog_by_game.items():
            try:
                loaded = await identities.get_songs_by_ids(
                    gc, [parsed for _, parsed in pairs]
                )
            except Exception:
                loaded = {}
            for raw_sid, parsed in pairs:
                song = loaded.get(parsed)
                if song is not None:
                    try:
                        song.catalog_only = True
                    except Exception:
                        pass
                    resolved[(gc, raw_sid)] = (song, sites)
    return resolved


def _normalize_chart_type(value: str | None) -> str | None:
    cleaned = (value or "").strip().lower()
    if not cleaned:
        return None
    if cleaned == "std":
        return "standard"
    return cleaned


def _pick_chart_label(
    charts: list[dict[str, Any]], ref: ChartRefSpec
) -> str:
    if not charts:
        return ""
    want_type = _normalize_chart_type(ref.chart_type)
    want_index = ref.level_index
    for chart in charts:
        if want_type and _normalize_chart_type(chart["chart_type"]) != want_type:
            continue
        if want_index is not None and chart["level_index"] != want_index:
            continue
        if want_type or want_index is not None:
            return chart["label"]
    if want_index is not None:
        for chart in charts:
            if chart["level_index"] == want_index:
                return chart["label"]
    return ""


async def resolve_task_catalog_metadata(
    tasks: Iterable[TaskSpec | tuple[str, str, TaskSpec]],
) -> dict[str | tuple[str, str, str], TaskCatalogMetadata]:
    linked: list[tuple[str | tuple[str, str, str], TaskSpec]] = []
    for entry in tasks:
        if isinstance(entry, tuple):
            stage_id, track_id, task = entry
            key: str | tuple[str, str, str] = (stage_id, track_id, task.task_id)
        else:
            task = entry
            key = task.task_id
        if task.chart_ref is not None:
            linked.append((key, task))
    if not linked:
        return {}

    songs = await _fetch_songs_for_refs(
        task.chart_ref for _, task in linked if task.chart_ref is not None
    )
    metadata: dict[str | tuple[str, str, str], TaskCatalogMetadata] = {}
    for key, task in linked:
        ref = task.chart_ref
        if ref is None:
            continue
        gc = ref.game_code.strip().lower()
        sid = ref.song_id.strip()
        fetched = songs.get((gc, sid))
        if fetched is not None:
            song, sites = fetched
            title = str(getattr(song, "title", None) or task.title or task.task_id)
            artist = str(getattr(song, "artist", "") or "").strip()
            image_name = str(getattr(song, "image_name", "") or "").strip()
            jacket_url = resolve_song_jacket_url(
                gc,
                sid,
                image_name,
                arcade_sites=sites,
                catalog_only=bool(getattr(song, "catalog_only", False)),
            )
            chart_label = _pick_chart_label(
                build_song_charts(gc, sid, song), ref
            )
        else:
            title = task.title or task.task_id
            artist = ""
            jacket_url = resolve_song_jacket_url(gc, sid, None)
            chart_label = ""
        metadata[key] = TaskCatalogMetadata(
            game_code=gc,
            song_id=sid,
            title=title,
            artist=artist,
            chart_label=chart_label,
            jacket_url=jacket_url,
            lookup_command=song_lookup_command(gc, sid),
        )
    return metadata
