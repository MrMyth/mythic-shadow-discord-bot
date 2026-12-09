# modules/gaming/twitch_drops/client.py
from __future__ import annotations
import asyncio
import json
from datetime import datetime
from typing import Optional, Dict, Any, List
import aiohttp

from constants.base import TWITCH_GQL_CLIENT_ID
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from log_system.logger_helper import send_to_any_log
from modules_utils.net.http_client import HttpClient
from modules_utils.core.suppressed_log import log_suppressed_exception
from modules_utils.core.async_utils import safe_create_task
from constants.base import BROWSER_USER_AGENT

TWITCH_GQL_URL = "https://gql.twitch.tv/gql"
# Twitch GQL: не более 15 root field aliases в одном запросе (400 при превышении).
# Один батч = 15 каналов; 125 каналов = 9 батчей (8 по 15 + 1 на 5).
GQL_ROOT_ALIAS_LIMIT = 15
GQL_CHANNEL_BATCH_SIZE = GQL_ROOT_ALIAS_LIMIT
MAX_TRACKED_CHANNELS = 125
# Публичный client-id Twitch из constants (был захардкожен)
TWITCH_CLIENT_ID = TWITCH_GQL_CLIENT_ID


def _parse_iso_datetime(dt_str: Optional[str]) -> Optional[datetime]:
    if not dt_str or not isinstance(dt_str, str):
        return None
    try:
        clean_str = dt_str.replace("Z", "+00:00")
        return datetime.fromisoformat(clean_str)
    except Exception:
        return None


def safe_get(data: Any, *keys: Any, default: Any = None) -> Any:
    """Безопасно извлекает вложенные данные из словарей/списков, предотвращая AttributeError при None."""
    curr = data
    for k in keys:
        if curr is None:
            return default
        if isinstance(curr, dict) and isinstance(k, (str, int)):
            curr = curr.get(k)
        elif isinstance(curr, (list, tuple)) and isinstance(k, int):
            if 0 <= k < len(curr):
                curr = curr[k]
            else:
                return default
        else:
            return default
    return curr if curr is not None else default


class TwitchDropsClient:
    """Клиент для выполнения GQL-запросов к Twitch API и поиска активных кампаний Drops."""

    def __init__(
        self,
        gql_url: str = TWITCH_GQL_URL,
        client_id: str = TWITCH_CLIENT_ID
    ):
        self.gql_url = gql_url
        self.client_id = client_id

    async def fetch_active_drops_campaigns(
        self,
        monitored_games: Optional[List[str]] = None,
        monitored_channels: Optional[List[str]] = None
    ) -> Dict[str, Dict[str, Any]]:
        """
        Выполняет GQL запросы к Twitch для поиска всех активных кампаний Drops.
        Возвращает словарь {campaign_id: campaign_data}.
        """
        session = await HttpClient.get_session()
        headers = {
            "Client-ID": self.client_id,
            "User-Agent": BROWSER_USER_AGENT,
            "Content-Type": "application/json"
        }
        timeout = aiohttp.ClientTimeout(total=15)

        async def _gql_post(query: str, timeout_override: Optional[aiohttp.ClientTimeout] = None):
            """
            POST на GQL. Возвращает (data, error_str).
            Одним повтором гасим перемежающиеся 400/429/5xx (Twitch GQL часто
            отвечает 400 на резкие очереди запросов). При финальном фейле
            возвращаем первые 300 символов тела ответа — точную причину.
            """
            to = timeout_override or timeout
            for attempt in (1, 2):
                try:
                    async with session.post(self.gql_url, json={"query": query}, headers=headers, timeout=to) as resp:
                        if resp.status == 200:
                            try:
                                return await resp.json(), None
                            except Exception as json_exc:
                                return None, f"invalid JSON: {json_exc}"
                        body = ""
                        try:
                            body = (await resp.text())[:300]
                        except Exception as _exc:
                            log_suppressed_exception(_exc, "modules/gaming/twitch_drops/client.py:_gql_post:response_text")
                        if attempt == 1 and (resp.status == 429 or resp.status >= 500 or resp.status == 400):
                            await asyncio.sleep(1.5)
                            continue
                        return None, f"HTTP {resp.status}: {body}" if body else f"HTTP {resp.status}"
                except Exception as e:
                    if attempt == 1:
                        await asyncio.sleep(1.5)
                        continue
                    return None, f"{type(e).__name__}: {e}"
            return None, "unreachable"

        async def _gql_post_plain(query: str, timeout_override: Optional[aiohttp.ClientTimeout] = None):
            """Как _gql_post, но без повторной попытки — для лёгких топовых запросов."""
            to = timeout_override or timeout
            try:
                async with session.post(self.gql_url, json={"query": query}, headers=headers, timeout=to) as resp:
                    if resp.status == 200:
                        return await resp.json(), None
                    body = ""
                    try:
                        body = (await resp.text())[:300]
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules/gaming/twitch_drops/client.py:_gql_post_plain:response_text")
                    return None, (f"HTTP {resp.status}: {body}" if body else f"HTTP {resp.status}")
            except Exception as e:
                return None, f"{type(e).__name__}: {e}"

        channel_ids: List[str] = []

        query_streams = """
        {
          streams(first: 30, options: { freeformTags: ["DropsEnabled", "Drops"] }) {
            edges {
              node {
                id
                game {
                  id
                  name
                  displayName
                }
                broadcaster {
                  id
                  login
                  displayName
                  profileImageURL(width: 300)
                }
              }
            }
          }
        }
        """

        query_top_games = """
        {
          games(first: 60) {
            edges {
              node {
                id
                displayName
                streams(first: 4, options: { freeformTags: ["DropsEnabled", "Drops"] }) {
                  edges {
                    node {
                      broadcaster {
                        id
                      }
                    }
                  }
                }
              }
            }
          }
        }
        """

        async def _fetch_streams():
            try:
                data, err = await _gql_post(query_streams)
                if err:
                    await send_to_any_log("warning", BotStrings.TWITCH_DROPS_QUERY_STREAMS_ERROR.format(error=err), emoji=LogEmojis.WARNING)
                    return []
                edges = safe_get(data, "data", "streams", "edges", default=[])
                cids = []
                if isinstance(edges, list):
                    for e in edges:
                        if isinstance(e, dict):
                            bid = safe_get(e, "node", "broadcaster", "id")
                            if bid:
                                cids.append(str(bid))
                return cids
            except Exception as e:
                await send_to_any_log("warning", BotStrings.TWITCH_DROPS_QUERY_STREAMS_ERROR.format(error=e), emoji=LogEmojis.WARNING)
            return []

        async def _fetch_top_games():
            try:
                data, err = await _gql_post_plain(query_top_games)
                if err:
                    # Не критично: топ-игры лишь расширяют список каналов
                    log_suppressed_exception(Exception(err), "modules/gaming/twitch_drops/client.py:_fetch_top_games")
                    return []
                game_edges = safe_get(data, "data", "games", "edges", default=[])
                cids = []
                if isinstance(game_edges, list):
                    for ge in game_edges:
                        if isinstance(ge, dict):
                            s_edges = safe_get(ge, "node", "streams", "edges", default=[])
                            if isinstance(s_edges, list):
                                for se in s_edges:
                                    if isinstance(se, dict):
                                        bid = safe_get(se, "node", "broadcaster", "id")
                                        if bid:
                                            cids.append(str(bid))
                return cids
            except Exception as _exc:
                log_suppressed_exception(_exc, "modules/gaming/twitch_drops/client.py:_fetch_top_games")
            return []

        streams_cids, top_games_cids = await asyncio.gather(_fetch_streams(), _fetch_top_games())
        channel_ids.extend(streams_cids)
        channel_ids.extend(top_games_cids)

        # Категории конкретных отслеживаемых игр
        if monitored_games:
            for game_name in monitored_games:
                if not isinstance(game_name, str) or not game_name.strip():
                    continue
                try:
                    # json.dumps экранирует кавычки, бэкслеши и переводы строк —
                    # простой replace('"') ломает GQL на именах с escaped-символами.
                    clean_game = json.dumps(game_name.strip(), ensure_ascii=False)
                    q_game = f"""
                    {{
                      game(name: {clean_game}) {{
                        id
                        displayName
                        streams(first: 15) {{
                          edges {{
                            node {{
                              id
                              broadcaster {{
                                id
                                login
                                displayName
                              }}
                            }}
                          }}
                        }}
                      }}
                    }}
                    """
                    g_data, g_err = await _gql_post(q_game)
                    if not g_err:
                        g_streams = safe_get(g_data, "data", "game", "streams", "edges", default=[])
                        if isinstance(g_streams, list):
                            for edge in g_streams:
                                if isinstance(edge, dict):
                                    bid = safe_get(edge, "node", "broadcaster", "id")
                                    if bid:
                                        channel_ids.append(str(bid))
                except Exception as _exc:
                    log_suppressed_exception(_exc, "modules/gaming/twitch_drops/client.py:fetch_active_drops_campaigns")

        # Отслеживаемые каналы
        if monitored_channels:
            for mc in monitored_channels:
                if str(mc).isdigit():
                    channel_ids.append(str(mc))

        unique_channels = list(dict.fromkeys(channel_ids))
        discovered_campaigns: Dict[str, Dict[str, Any]] = {}

        if not unique_channels:
            return discovered_campaigns

        # Лимит GQL — 15 root field aliases на один запрос; запросы режутся
        # батчами по GQL_CHANNEL_BATCH_SIZE, суммарный лимит — MAX_TRACKED_CHANNELS.
        # Если каналов больше капа, часть не попадёт в проверку — предупреждаем.
        if len(unique_channels) > MAX_TRACKED_CHANNELS:
            await send_to_any_log(
                "warning",
                BotStrings.TWITCH_DROPS_QUERY_CAMPAIGNS_ERROR.format(
                    error=(
                        f"{str(BotStrings.TD_CFG_CHANNELS)}: {len(unique_channels)} > "
                        f"{MAX_TRACKED_CHANNELS}"
                    )
                ),
                emoji=LogEmojis.WARNING,
            )

        chunk_size = GQL_CHANNEL_BATCH_SIZE
        batch_timeout = aiohttp.ClientTimeout(total=20)
        batch_tasks = []

        for i in range(0, min(len(unique_channels), MAX_TRACKED_CHANNELS), chunk_size):
            chunk = unique_channels[i:i + chunk_size]
            batch_query = "{\n"
            for idx, cid in enumerate(chunk):
                batch_query += f"""  c_{idx}: channel(id: "{cid}") {{
    id
    displayName
    viewerDropCampaigns {{
      id
      name
      status
      startAt
      endAt
      detailsURL
      game {{
        id
        displayName
        name
        boxArtURL(width: 600, height: 800)
      }}
      timeBasedDrops {{
        id
        name
        startAt
        endAt
        requiredMinutesWatched
        benefitEdges {{
          benefit {{
            id
            name
            imageAssetURL
          }}
        }}
      }}
    }}
  }}\n"""
            batch_query += "}"

            async def _fetch_batch(bq=batch_query):
                camps: Dict[str, Dict[str, Any]] = {}
                res, err = await _gql_post(bq, batch_timeout)
                if err:
                    await send_to_any_log("warning", BotStrings.TWITCH_DROPS_QUERY_CAMPAIGNS_ERROR.format(error=err), emoji=LogEmojis.WARNING)
                    return camps
                res_data = res.get("data") if isinstance(res, dict) else None
                if isinstance(res_data, dict):
                    for _, v in res_data.items():
                        if isinstance(v, dict):
                            campaigns = v.get("viewerDropCampaigns")
                            if isinstance(campaigns, list):
                                for camp in campaigns:
                                    if isinstance(camp, dict) and camp.get("id"):
                                        cid = str(camp["id"])
                                        camps[cid] = camp
                return camps

            # Разносим старты батчей, чтобы не слать тяжёлые запросы одновременным залпом.
            # safe_create_task запускает корутину сразу и регистрирует её в реестре
            # живых задач (корректная отмена при остановке бота).
            task = safe_create_task(_fetch_batch())
            if task is not None:
                batch_tasks.append(task)
            await asyncio.sleep(0.25)

        results = await asyncio.gather(*batch_tasks) if batch_tasks else []
        for batch_dict in results:
            discovered_campaigns.update(batch_dict)

        return discovered_campaigns
