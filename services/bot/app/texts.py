"""Message strings of the bot, resolved through the active GERBANG_LANG catalog (see app/i18n)."""
from app.i18n import lazy_namespace

__getattr__ = lazy_namespace("texts")
