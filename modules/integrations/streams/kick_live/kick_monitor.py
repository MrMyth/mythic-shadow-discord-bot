# modules/integrations/streams/kick_live/kick_monitor.py
from typing import Dict, Any, Optional, List
from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.streams.base_stream_monitor import BaseStreamMonitor
from modules_utils.streams.generic_stream_database import GenericStreamDatabase
from modules_utils.core.suppressed_log import log_suppressed_exception

class KickMonitor(BaseStreamMonitor):
    """Монитор стримов для Kick."""

    def __init__(self, platform_name: str, config: Dict[str, Any], discord_bot, db_helper: Optional[GenericStreamDatabase] = None):
        super().__init__(platform_name, config, discord_bot, db_helper)

    def _parse_kick_payload(self, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        livestream = data.get("livestream")
        if not livestream or not livestream.get("is_live"):
            return None
        return {
            "stream_id": str(livestream.get("id")),
            "title": livestream.get("session_title", "Kick Live"),
            "url": f"https://kick.com/{self.platform_id}",
            "author": data.get("user", {}).get("username", self.platform_id),
            "game": (livestream.get("categories") or [{}])[0].get("name", ""),
            "viewers": livestream.get("viewer_count", 0),
            "image": livestream.get("thumbnail", {}).get("url"),
            "avatar": data.get("user", {}).get("profile_pic") or data.get("user", {}).get("avatar"),
        }

    async def fetch_current_streams(self) -> List[Dict[str, Any]]:
        """Получает статус стрима через Kick API (неофициальный) с авто-fallback на Selenium."""
        from modules_utils.net.http_client import HttpClient
        from modules_utils.net.selenium_helper import SeleniumHelper
        url = f"https://kick.com/api/v1/channels/{self.platform_id}"
        
        streams = []
        need_selenium = False
        conclusive = False
        try:
            data = await HttpClient.get(url)
            if isinstance(data, dict):
                parsed = self._parse_kick_payload(data)
                if parsed:
                    streams.append(parsed)
                conclusive = True
            else:
                # Любой не-dict ответ (None / блокировка / мусор) → Selenium.
                # (looks_blocked-ветка удалена: обе ветки делали одно и то же.)
                need_selenium = True
        except Exception as e:
            need_selenium = True
            await send_to_any_log(
                "warning",
                BotStrings.LOG_KICK_KICK_HTTPCLIENT_SELENIUM.format(self_platform_id=self.platform_id, e=e),
                emoji=LogEmojis.WARNING
            )

        if need_selenium and not conclusive:
            try:
                import asyncio
                import json
                from modules_utils.net.selenium_helper import SeleniumHelper
                
                # Запускаем headless-браузер с отдельной изолированной папкой для профиля
                html_source = await asyncio.to_thread(
                    SeleniumHelper.fetch_page_source, 
                    url, 
                    f"kick_{self.platform_id}_profile",
                    4.0  # даем время на выполнение JS и прохождение Cloudflare
                )
                
                if html_source:
                    data = None
                    try:
                        from bs4 import BeautifulSoup
                        soup = BeautifulSoup(html_source, "html.parser")
                        pre = soup.find("pre")
                        if pre:
                            data = json.loads(pre.get_text().strip())
                        else:
                            body = soup.find("body")
                            if body:
                                body_text = body.get_text().strip()
                                if body_text.startswith("{") and body_text.endswith("}"):
                                    data = json.loads(body_text)
                    except Exception as _exc:
                        log_suppressed_exception(_exc, "modules/integrations/streams/kick_live/kick_monitor.py:fetch_current_streams")
                        
                    if not data:
                        try:
                            import re
                            match = re.search(r'\{.*\}', html_source, re.DOTALL)
                            if match:
                                data = json.loads(match.group(0))
                        except Exception as _exc:
                            log_suppressed_exception(_exc, "modules/integrations/streams/kick_live/kick_monitor.py:fetch_current_streams")
                            
                    if data and isinstance(data, dict):
                        parsed = self._parse_kick_payload(data)
                        if parsed:
                            streams.append(parsed)
                            await send_to_any_log(
                                "success",
                                BotStrings.LOG_KICK_KICK_SELENIUM_CLOUDFLARE.format(self_platform_id=self.platform_id),
                                emoji=LogEmojis.SUCCESS
                            )
                        conclusive = True
            except Exception as e:
                await send_to_any_log(
                    "error", 
                    BotStrings.LOG_KICK_KICK_SELENIUM.format(self_platform_id=self.platform_id, e=e), 
                    emoji=LogEmojis.ERROR
                )

        if not conclusive:
            raise RuntimeError(
                str(BotStrings.LOG_STREAM_LIVE_STATUS_UNAVAILABLE.format(
                    platform_name=self.platform_name,
                    platform_id=self.platform_id,
                ))
            )
        return streams
