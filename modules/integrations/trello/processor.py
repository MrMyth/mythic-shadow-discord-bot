# modules/integrations/trello/processor.py
from __future__ import annotations
from typing import Dict, List, Any

from log_system.logger_helper import send_to_any_log
from constants.emojis import LogEmojis
from constants.strings import BotStrings
from modules_utils.core.text_filter import TextFilter
from modules.integrations.trello.client import TrelloClient
from modules.integrations.trello.trello_database import TrelloDatabase


class TrelloBoardProcessor:
    """
    Обработчик досок Trello: парсит карточки, фильтрует закрытые/игнорируемые,
    вычисляет хэши и выявляет новые или обновленные карточки.
    """

    def __init__(self, db: TrelloDatabase):
        self.db = db
        self.client = TrelloClient()

    async def process_board(self, board_config: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Обрабатывает одну доску Trello и возвращает список новых/изменённых карточек."""
        board_shortlink = board_config.get("shortlink")
        board_name = board_config.get("name") or str(BotStrings.TRELLO_UNKNOWN_BOARD)
        if not board_shortlink:
            await send_to_any_log(
                "error",
                BotStrings.LOG_TRELLO_SHORTLINK.format(board_name=board_name),
                emoji=LogEmojis.ERROR
            )
            return []

        board_data = await self.client.fetch_board_json(board_shortlink)
        board_id = str(board_data.get("id", board_shortlink))
        cards = board_data.get("cards", [])
        updated_cards = []

        # Загружаем сохраненный маппинг checksum из SQLite для быстрой O(1) сверки
        saved_checksums = await self.db.get_board_cards_map(board_id)

        for card in cards:
            if card.get("closed", False):
                continue

            card_id = card.get("id")
            if not card_id:
                continue

            card_id_str = str(card_id)

            # Фильтрация по стоп-словам
            name = card.get("name", "")
            desc = card.get("desc", "")
            context = f"Trello:{board_name}"
            if TextFilter.should_skip(name, board_config, context=context) or \
               TextFilter.should_skip(desc, board_config, context=context):
                continue

            checksum = self.client.checksum_card(card)

            if card_id_str not in saved_checksums or saved_checksums[card_id_str] != checksum:
                card["_calculated_checksum"] = checksum
                card["_board_id"] = board_id
                updated_cards.append(card)

        return updated_cards
