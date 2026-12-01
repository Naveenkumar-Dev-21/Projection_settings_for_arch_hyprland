"""Per-monitor memory: remembers the last-used settings for each display."""

from __future__ import annotations

import json
import os

from .backup import STATE_DIR
from .monitor_config import MonitorConfiguration

STATE_FILE = os.path.join(STATE_DIR, "monitors.json")


class MonitorMemory:
    """Remembers mode/scale/position per physical monitor identity.

    Keyed by MonitorConfiguration.key (serial, else make+model) so settings
    survive a replug onto a different connector.
    """

    def __init__(self, path: str = STATE_FILE) -> None:
        self.path = path
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._data = self._load()

    def _load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def save(self) -> None:
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self._data, fh, indent=1)
        os.replace(tmp, self.path)

    # ---- monitor settings ---------------------------------------------

    def remember(self, mon: MonitorConfiguration) -> None:
        if mon.disabled:
            return
        self._data.setdefault("monitors", {})[mon.key] = {
            "name": mon.name,
            "label": mon.label,
            "mode": mon.mode.as_keyword(),
            "scale": mon.scale,
            "transform": mon.transform,
        }

    def recall(self, mon: MonitorConfiguration) -> dict | None:
        return self._data.get("monitors", {}).get(mon.key)

    def recall_mode(self, mon: MonitorConfiguration) -> str | None:
        """A remembered mode, only if the panel still advertises it."""
        saved = self.recall(mon)
        if not saved:
            return None
        wanted = saved.get("mode")
        for candidate in mon.available_modes:
            if candidate.as_keyword() == wanted:
                return wanted
        return None

    # ---- last mode / preferences --------------------------------------

    @property
    def last_mode(self) -> str | None:
        return self._data.get("last_mode")

    @last_mode.setter
    def last_mode(self, value: str) -> None:
        self._data["last_mode"] = value

    @property
    def extend_position(self) -> str:
        return self._data.get("extend_position", "right")

    @extend_position.setter
    def extend_position(self, value: str) -> None:
        self._data["extend_position"] = value
