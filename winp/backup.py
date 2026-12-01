"""ConfigurationBackup -- snapshots monitor state before anything is touched."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass

from .detector import DisplayState
from .monitor_config import MonitorConfiguration

STATE_DIR = os.path.join(
    os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")), "winp"
)
SNAPSHOT_FILE = os.path.join(STATE_DIR, "snapshots.json")
MAX_SNAPSHOTS = 20


@dataclass
class Snapshot:
    """A restorable monitor layout."""

    timestamp: float
    mode: str              # the winp mode active when this was taken
    monitors: list[MonitorConfiguration]
    label: str = ""

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp,
            "mode": self.mode,
            "label": self.label,
            "monitors": [m.to_dict() for m in self.monitors],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Snapshot":
        return cls(
            timestamp=float(data.get("timestamp", 0)),
            mode=data.get("mode", "unknown"),
            label=data.get("label", ""),
            monitors=[
                MonitorConfiguration.from_dict(d) for d in data.get("monitors", [])
            ],
        )

    def describe(self) -> str:
        when = time.strftime("%H:%M:%S", time.localtime(self.timestamp))
        live = [m for m in self.monitors if not m.disabled]
        parts = [f"{m.name} {m.pretty_mode()}" for m in live] or ["none"]
        return f"{when}  {self.mode}  [{', '.join(parts)}]"


class ConfigurationBackup:
    """Append-only ring of layout snapshots on disk.

    Persisting to disk (not just memory) is what lets a later session, or a
    recovery run after a crash, put the user's displays back.
    """

    def __init__(self, path: str = SNAPSHOT_FILE) -> None:
        self.path = path
        os.makedirs(os.path.dirname(self.path), exist_ok=True)

    # ---- io -----------------------------------------------------------

    def _load_raw(self) -> list[dict]:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _write_raw(self, items: list[dict]) -> None:
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(items[-MAX_SNAPSHOTS:], fh, indent=1)
        os.replace(tmp, self.path)

    # ---- api ----------------------------------------------------------

    def capture(self, state: DisplayState, mode: str, label: str = "") -> Snapshot:
        snap = Snapshot(time.time(), mode, list(state.monitors), label)
        items = self._load_raw()
        items.append(snap.to_dict())
        self._write_raw(items)
        return snap

    def history(self) -> list[Snapshot]:
        """Newest first."""
        return [Snapshot.from_dict(d) for d in reversed(self._load_raw())]

    def latest(self) -> Snapshot | None:
        items = self.history()
        return items[0] if items else None

    def previous(self) -> Snapshot | None:
        """The layout before the most recent change -- 'Restore Previous'."""
        items = self.history()
        return items[1] if len(items) > 1 else None
