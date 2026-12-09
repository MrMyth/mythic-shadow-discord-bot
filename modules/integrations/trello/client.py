# modules/integrations/trello/client.py
from __future__ import annotations
import hashlib
import json
from typing import Dict, Any


class TrelloClient:
    """
    Клиент для взаимодействия с открытым JSON API досок Trello.
    Отвечает за сетевые запросы и расчет контрольных сумм карточек.
    """

    @staticmethod
    async def fetch_board_json(board_shortlink: str) -> Dict[str, Any]:
        """Загружает полное JSON-содержимое доски Trello по её shortlink."""
        from modules_utils.net.http_client import HttpClient

        url = f"https://trello.com/b/{board_shortlink}.json"
        data = await HttpClient.get(url)
        if isinstance(data, str):
            data = json.loads(data)
        if not isinstance(data, dict):
            raise ValueError("Trello board response must be a JSON object")
        return data

    @staticmethod
    def checksum_card(card: Dict[str, Any]) -> str:
        """
        Вычисляет MD5-хэш значимых полей карточки (название, описание, дата последней активности).
        """
        relevant_data = (
            card.get("name", ""),
            card.get("desc", ""),
            card.get("dateLastActivity", "")
        )
        return hashlib.md5(str(relevant_data).encode("utf-8")).hexdigest()
