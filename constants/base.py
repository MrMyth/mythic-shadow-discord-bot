# constants/base.py

USE_VK_RU_DOMAIN = True

# Единый User-Agent для HTTP-запросов бота. Раньше строка была скопирована
# в 8 файлов с расходящимися версиями Chrome (120/124).
# Публичный web client-id Twitch для GQL (общепринятая практика; раньше был
# скопирован в два модуля)
TWITCH_GQL_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"

# Единый fallback-URL страницы кампаний Drops (был продублирован в 4 местах)
TWITCH_DROPS_CAMPAIGNS_URL = "https://www.twitch.tv/drops/campaigns"

BROWSER_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"



class _TextMeta(type):
    """Неизвестный ключ константы — ошибка программиста, а не пустая строка."""
    def __getattr__(cls, name: str):
        raise AttributeError(f"{cls.__name__} не содержит константу {name!r}")


class _classproperty:
    def __init__(self, fget):
        self.fget = fget

    def __get__(self, obj, owner):
        return self.fget(owner)


class Text(metaclass=_TextMeta):
    @_classproperty
    def INFO_EMBED(cls):
        from constants.strings import BotStrings
        return BotStrings.INFO_EMBED


class ContentTypes(metaclass=_TextMeta):
    ARTICLE = "article"
    AUDIO = "audio"
    CLIP = "clip"
    DOC = "doc"
    LINK = "link"
    MAP = "map"
    MARKET = "market"
    PHOTO = "photo"
    POLL = "poll"
    VIDEO = "video"


class DefaultAttachmentSettings(metaclass=_TextMeta):
    AS_FILE = False
    ENABLED = True
    MUSTBE = False
    SKIP_IF_ONLY = False


class DiscordLimits(metaclass=_TextMeta):
    MAX_EMBEDS = 10
    MAX_FIELD_VALUE = 1024
    MAX_FILE_SIZE = 25 * 1024 * 1024
    MAX_TEXT_LENGTH = 2000


class PhotoDelay(metaclass=_TextMeta):
    SECONDS = 10


class PhotoExtensions(metaclass=_TextMeta):
    ALLOWED = ('jpg', 'jpeg', 'png', 'gif', 'webp')
    DEFAULT = 'jpg'


class VKAPI(metaclass=_TextMeta):
    DOMAIN = "vk.ru" if USE_VK_RU_DOMAIN else "vk.com"
    BASE_URL = f"https://api.{DOMAIN}/method"
    BASE_URL_VK_LIVE = "live.vkvideo.ru"
    BASE_URL_VK_VIDEO = "vk.com"
    VERSION = "5.241"
    TIMEOUT = 30
    GROUP_PHOTO_FIELD = "photo_max"
    GROUP_PHOTO_FIELDS = (
        "photo_max_orig",
        "photo_max",
        "photo_400_orig",
        "photo_400",
        "photo_200",
    )
    USER_PHOTO_FIELDS = (
        "photo_max_orig",
        "photo_max",
        "photo_400",
        "photo_200",
    )
    FILTER_OWNER = "owner"
    METHODS = {
        'RESOLVE_SCREEN_NAME': 'utils.resolveScreenName',
        'VIDEO_GET': 'video.getLiveStatus',
        'GET_GROUP_BY_ID': 'groups.getById',
        'WALL_GET': 'wall.get',
    }


class VKConstants(metaclass=_TextMeta):
    GROUP_PREFIXES = ("club", "public", "group")
    USER_PREFIXES = ("id",)
