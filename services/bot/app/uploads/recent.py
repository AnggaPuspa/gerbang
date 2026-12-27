"""Recent attachments per chat. Metadata only, never file bytes.

An in-memory cache, written through to the ``session_attachment`` SQLite table when a
store is given, so the list survives a restart within the TTL. The TTL runs on a
wall clock for stored rows and on the monotonic clock for live items. Stored rows carry
metadata only: the snippet and caption text lives in memory for the process lifetime and
is empty after a restart.
"""
from __future__ import annotations

import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable

MAX_CHATS = 20
MAX_ITEMS = 10
SNIPPET_MAX = 400
log = logging.getLogger(__name__)
RECENT_KEY = "recent_attachments"
_ALL_WORDS = frozenset({"semua", "semuanya", "all", "kedua", "ketiganya", "keduanya"})
_INDEX_RE = re.compile(r"^(?:#|no\.?\s*|file\s*)?(\d{1,3})$", re.IGNORECASE)


@dataclass
class RecentItem:
    file_id: str
    kind: str  # "photo" | "document"
    mime: str
    name: str
    size: int
    caption: str
    snippet: str
    created: float
    uploads: dict[str, str] = field(default_factory=dict)  # folder -> final path
    index: int = 0  # 1-based, increasing, never reused within a chat until /baru
    file_unique_id: str = ""
    routing_checked: bool = False  # a folder conflict was already handled for this item
    chat_id: object = None

    @property
    def sent_at(self) -> float:
        return self.created


def _norm(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"\s+", " ", s).strip()


class RecentAttachments:
    def __init__(
        self,
        ttl_seconds: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_chats: int = MAX_CHATS,
        max_items: int = MAX_ITEMS,
        rows: Any = None,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._ttl = float(ttl_seconds)
        self._clock = clock
        self._max = max_chats
        self._max_items = max(1, int(max_items))
        self._items: dict[object, list[RecentItem]] = {}
        self._counters: dict[object, int] = {}
        self._rows = rows  # AttachmentRows or None
        self._wall = wall
        self._loaded: set[object] = set()
        self._failed = False
        # chats whose rows could not be deleted yet, with the wall time of the clear
        self._pending_clear: dict[object, float] = {}
        self.purge_stored()

    def _db(self, action: Callable[[], None]) -> None:
        self._failed = False
        if self._rows is None:
            return
        try:
            action()
        except Exception as exc:  # noqa: BLE001 - the cache keeps working without the table
            self._failed = True
            log.warning("attachment store failed: %s", type(exc).__name__)

    def purge_stored(self) -> None:
        """Delete expired rows (startup and on every write)."""
        if self._rows is not None:
            self._db(lambda: self._rows.purge_before(self._wall() - self._ttl))
            self._retry_clears()

    def _retry_clears(self) -> None:
        for chat_id, cleared_at in list(self._pending_clear.items()):
            # Only rows at or before the clear time go; rows written since stay.
            self._db(lambda c=chat_id, t=cleared_at: self._rows.delete_chat(c, t))
            if not self._failed:
                self._pending_clear.pop(chat_id, None)

    def _sent_wall(self, item: RecentItem) -> float:
        return self._wall() - max(0.0, self._clock() - item.created)

    def touch(self, item: RecentItem) -> None:
        """Persist a change made to an item (uploads, snippet, routing_checked)."""
        if self._rows is None or item.chat_id is None:
            return
        if item in self._items.get(item.chat_id, ()):
            self._db(lambda: self._rows.save(item.chat_id, item, self._sent_wall(item)))

    def _load(self, chat_id: object) -> None:
        """Fill the cache of a chat from SQLite once (rows older than the TTL are skipped)."""
        if self._rows is None or chat_id in self._loaded:
            return
        self._loaded.add(chat_id)
        box: list[list[dict]] = []
        self._db(lambda: box.append(self._rows.load(chat_id, self._wall() - self._ttl)))
        if not box or not box[0] or chat_id in self._items:
            return
        now_w, now_m = self._wall(), self._clock()
        items = []
        for r in box[0][-self._max_items :]:
            items.append(
                RecentItem(
                    file_id=r["file_id"], kind=r["kind"], mime=r["mime"], name=r["name"],
                    size=int(r["size"]), caption=r["caption"], snippet=r["snippet"],
                    created=now_m - max(0.0, now_w - float(r["sent_at"])),
                    uploads=dict(r["uploads"]), index=int(r["idx"]),
                    file_unique_id=r["file_unique_id"],
                    routing_checked=bool(r["routing_checked"]), chat_id=chat_id,
                )
            )
        self._items[chat_id] = items
        self._counters[chat_id] = max(i.index for i in items)

    def _purge(self) -> None:
        now = self._clock()
        for key in list(self._items):
            alive = [i for i in self._items[key] if now - i.created <= self._ttl]
            if alive:
                self._items[key] = alive
            else:
                del self._items[key]
                self._counters.pop(key, None)

    def put(
        self,
        chat_id: object,
        *,
        file_id: str,
        kind: str,
        mime: str = "",
        name: str = "",
        size: int = 0,
        caption: str = "",
        snippet: str = "",
        file_unique_id: str = "",
    ) -> RecentItem:
        self._load(chat_id)
        self._purge()
        self.purge_stored()
        items = self._items.pop(chat_id, None)  # re-insert chat as the newest
        if items is None:
            items = []
            while len(self._items) >= self._max:
                evicted = next(iter(self._items))
                del self._items[evicted]
                self._counters.pop(evicted, None)
                self._loaded.discard(evicted)
        self._items[chat_id] = items
        now = self._clock()
        for old in items:
            same = (
                old.file_unique_id == file_unique_id
                if file_unique_id and old.file_unique_id
                else old.file_id == file_id
            )
            if same:  # the same file sent again: keep its index and saved paths
                old.created = now
                old.caption = caption[:300] or old.caption
                old.snippet = snippet[:SNIPPET_MAX] or old.snippet
                items.remove(old)
                items.append(old)
                self.touch(old)
                return old
        index = self._counters.get(chat_id, 0) + 1
        self._counters[chat_id] = index
        item = RecentItem(
            file_id=file_id,
            kind=kind,
            mime=mime,
            name=name,
            size=int(size or 0),
            caption=caption[:300],
            snippet=snippet[:SNIPPET_MAX],
            created=now,
            index=index,
            file_unique_id=file_unique_id,
            chat_id=chat_id,
        )
        items.append(item)
        dropped = items[: max(0, len(items) - self._max_items)]
        del items[: len(dropped)]
        for old in dropped:
            self._db(lambda old=old: self._rows.delete_index(chat_id, old.index))
        self.touch(item)
        return item

    def items(self, chat_id: object) -> list[RecentItem]:
        """Live attachments of the chat, oldest first."""
        self._load(chat_id)
        self._purge()
        return list(self._items.get(chat_id, ()))

    def latest(self, chat_id: object) -> RecentItem | None:
        found = self.items(chat_id)
        return found[-1] if found else None

    def get(self, chat_id: object) -> RecentItem | None:
        """The latest attachment (kept for older callers)."""
        return self.latest(chat_id)

    def find(self, chat_id: object, selector: object) -> list[RecentItem]:
        """Attachments picked by 1-based index, name (exact or substring) or 'semua'."""
        found = self.items(chat_id)
        if isinstance(selector, bool) or selector is None:
            return []
        if isinstance(selector, int):
            return [i for i in found if i.index == selector]
        sel = _norm(str(selector))
        if not sel:
            return []
        if sel in _ALL_WORDS:
            return found
        match = _INDEX_RE.match(sel)
        if match:
            return [i for i in found if i.index == int(match.group(1))]
        exact = [i for i in found if _norm(i.name) == sel]
        if exact:
            return exact
        stem = [i for i in found if _norm(i.name).rsplit(".", 1)[0] == sel]
        if stem:
            return stem
        return [i for i in found if _norm(i.name) and sel in _norm(i.name)]

    def age(self, item: RecentItem) -> float:
        """Seconds since the attachment arrived (never negative)."""
        return max(0.0, self._clock() - item.created)

    def set_snippet(self, chat_id: object, file_id: str, snippet: str) -> None:
        for item in self.items(chat_id):
            if item.file_id == file_id:
                item.snippet = snippet[:SNIPPET_MAX]
                self.touch(item)

    def clear(self, chat_id: object) -> None:
        self._items.pop(chat_id, None)
        self._counters.pop(chat_id, None)
        if self._rows is None:
            self._loaded.discard(chat_id)
            return
        self._db(lambda: self._rows.delete_chat(chat_id))
        if self._failed:
            # Keep the chat marked as loaded so old rows are not read back, and retry later.
            self._loaded.add(chat_id)
            self._pending_clear[chat_id] = self._wall()
        else:
            self._loaded.discard(chat_id)
            self._pending_clear.pop(chat_id, None)

    def __len__(self) -> int:
        self._purge()
        return len(self._items)
