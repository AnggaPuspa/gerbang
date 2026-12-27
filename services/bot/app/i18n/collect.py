"""Turn a constants-only module into namespaced catalog entries."""
from __future__ import annotations

from types import ModuleType
from typing import Any


def collect(namespace: str, *modules: ModuleType) -> dict[str, Any]:
    """``{"<namespace>.<NAME>": value}`` for every upper-case constant of ``modules``."""
    out: dict[str, Any] = {}
    for module in modules:
        for name, value in vars(module).items():
            if name.isupper() and not name.startswith("_"):
                out[f"{namespace}.{name}"] = value
    return out
