# constants/colors.py

class _ColorMeta(type):
    def __getattr__(cls, name: str):
        return 0x3498DB

class LoggerColors:
    DEBUG = "#808080"
    INFO = "#A020F0"
    SUCCESS = "#00FF00"
    WARNING = "#FFFF00"
    ERROR = "#FF0000"
    CRITICAL = "#FF00FF"

class DefaultColors(metaclass=_ColorMeta):
    DEFAULT = 0x3498DB
