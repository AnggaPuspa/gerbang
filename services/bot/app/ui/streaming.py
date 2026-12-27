"""Draft streaming for /ask answers (Bot API ``sendMessageDraft``).

Soft by design: any exception disables the streamer for that answer, the
exception type is logged once (never text), and the final ``sendMessage`` is
unaffected. Drafts are plain text, private chat only, and replaced by the final
message.
"""
from __future__ import annotations

import logging
import random
from datetime import datetime

from app.clock import Clock

logger = logging.getLogger(__name__)

DRAFT_MAX_CHARS = 4000


class DraftStreamer:
    def __init__(
        self,
        bot,
        chat_id: int,
        *,
        enabled: bool,
        clock: Clock,
        min_interval: float = 1.0,
    ) -> None:
        self._bot = bot
        self._chat_id = chat_id
        self._enabled = bool(enabled)
        self._clock = clock
        self._min_interval = min_interval
        self._draft_id = random.randint(1, 2**31 - 1)  # one id per answer, never 0
        self._buffer = ""
        self._last_push: datetime | None = None
        self._logged = False

    @property
    def active(self) -> bool:
        return self._enabled

    @property
    def draft_id(self) -> int:
        return self._draft_id

    async def _push(self, text: str) -> None:
        if not self._enabled:
            return
        try:
            await self._bot.send_message_draft(
                chat_id=self._chat_id, draft_id=self._draft_id, text=text
            )
        except Exception as exc:  # noqa: BLE001 - streaming is optional
            self._enabled = False
            if not self._logged:
                self._logged = True
                logger.warning("draft streaming disabled (%s)", type(exc).__name__)
            return
        self._last_push = self._clock.now()

    async def start(self) -> None:
        """Empty-text draft: Telegram shows its "Thinking..." placeholder."""
        await self._push("")

    async def status(self, text: str) -> None:
        await self._push(text)

    async def feed(self, delta: str) -> None:
        if not self._enabled or not delta:
            return
        self._buffer += delta
        now = self._clock.now()
        if (
            self._last_push is not None
            and (now - self._last_push).total_seconds() < self._min_interval
        ):
            return
        await self._push(self._buffer[-DRAFT_MAX_CHARS:])

    async def reset(self) -> None:
        """The router fell back to a non-streamed answer: drop the buffer."""
        self._buffer = ""

    async def on_delta(self, delta: str | None) -> None:
        """Adapter for ``OpenRouterRouter.chat_stream``: ``None`` is the reset sentinel."""
        if delta is None:
            await self.reset()
        else:
            await self.feed(delta)

    async def finish(self) -> None:
        """Stop. The final sendMessage replaces the draft; nothing to clean up."""
        self._enabled = False
        self._buffer = ""


def make_streamer(bot_data: dict, bot, chat_id) -> "DraftStreamer | None":
    """Streamer for the allowed user's private chat, or None (disabled or unsupported)."""
    settings = bot_data.get("settings")
    router = bot_data.get("router")
    if (
        settings is None
        or not getattr(settings, "ask_streaming_enabled", False)
        or not callable(getattr(router, "chat_stream", None))
        or bot is None
        or not callable(getattr(bot, "send_message_draft", None))
        or not isinstance(chat_id, int)
        or chat_id != getattr(settings, "allowed_user_id", None)
    ):
        return None
    clock = bot_data.get("clock")
    if clock is None:
        from app.clock import SystemClock

        clock = SystemClock()
    return DraftStreamer(bot, chat_id, enabled=True, clock=clock)
