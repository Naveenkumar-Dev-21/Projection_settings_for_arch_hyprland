"""HotkeyManager -- binds SUPER+P without rewriting the user's config.

Two facts drive the design on this machine:

* Hyprland keeps *every* bind registered for a key and runs them all, so simply
  adding SUPER+P on top of an existing SUPER+P would trigger both actions.
* The Caelestia config this system uses sources two user hook files that the
  dotfiles never overwrite: `hypr-vars.lua` (merged into the keybind variable
  table *before* binds are registered) and `hypr-user.lua` (loaded last).

So a clashing bind is relocated through `hypr-vars.lua` -- the config's own
supported override point -- and our bind goes into `hypr-user.lua`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time

from . import hypr

CAELESTIA_DIR = os.path.expanduser("~/.config/caelestia")
USER_HOOK = os.path.join(CAELESTIA_DIR, "hypr-user.lua")
VARS_HOOK = os.path.join(CAELESTIA_DIR, "hypr-vars.lua")
VARIABLES_LUA = os.path.expanduser("~/.config/hypr/variables.lua")
FALLBACK_HOOK = os.path.expanduser("~/.config/hypr/winp.lua")

BEGIN = "-- >>> winp (display projection) >>>"
END = "-- <<< winp (display projection) <<<"
VARS_MARK = "-- winp: relocated to free up the projection shortcut"

DEFAULT_KEY = "SUPER + P"
RELOCATE_TO = "SUPER + SHIFT + P"

_MODMASK = {"super": 64, "ctrl": 4, "alt": 8, "shift": 1}


def _block(binary: str, key: str, lid: bool = True) -> str:
    lines = [
        BEGIN,
        "-- Added by winp. Remove this block (or run `winp unbind`) to undo.",
        f'hl.bind("{key}", hl.dsp.exec_cmd("{binary} menu"))',
    ]
    if lid:
        lines += [
            "",
            "-- Keep a usable screen across lid events; `locked` so these still",
            "-- fire while the session is locked.",
            f'hl.bind("switch:on:Lid Switch", hl.dsp.exec_cmd("{binary} lid-close"),'
            " { locked = true })",
            f'hl.bind("switch:off:Lid Switch", hl.dsp.exec_cmd("{binary} lid-open"),'
            " { locked = true })",
        ]
    lines += [
        "",
        "-- Watch for monitors being plugged in or unplugged. `hl.exec_once`",
        "-- does not exist in this Hyprland build, so use the start event --",
        "-- the same idiom the rest of this config uses.",
        'hl.on("hyprland.start", function()',
        f'    hl.exec_cmd("{binary} watch")',
        "end)",
        END,
        "",
    ]
    return "\n".join(lines)


def normalise_key(key: str) -> tuple[int, str]:
    """'SUPER + P' -> (64, 'p')."""
    parts = [p.strip().lower() for p in key.split("+") if p.strip()]
    if not parts:
        return 0, ""
    mask = 0
    for part in parts[:-1]:
        mask |= _MODMASK.get(part, 0)
    return mask, parts[-1]


class HotkeyManager:
    def __init__(self, binary: str | None = None) -> None:
        self.binary = binary or _self_path()

    # ---- inspection ---------------------------------------------------

    def existing_binds(self, key: str = DEFAULT_KEY) -> list[dict]:
        """Live binds that already occupy this key combination."""
        mask, name = normalise_key(key)
        try:
            binds = json.loads(hypr._run([hypr.HYPRCTL, "binds", "-j"]))
        except (hypr.HyprError, json.JSONDecodeError, TypeError):
            return []
        return [
            b
            for b in (binds if isinstance(binds, list) else [])
            if str(b.get("key", "")).lower() == name
            and int(b.get("modmask", 0)) == mask
            and not b.get("submap")
        ]

    def conflict_variable(self, key: str = DEFAULT_KEY) -> str | None:
        """Find which Caelestia `kb*` variable holds this key, if any.

        Knowing the variable name is what lets us relocate the old binding
        cleanly instead of layering a second bind on the same key.
        """
        try:
            with open(VARIABLES_LUA, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            return None
        target = re.sub(r"\s+", "", key).lower()
        for match in re.finditer(
            r'^\s*(kb[A-Za-z0-9_]*)\s*=\s*"([^"]+)"', text, re.MULTILINE
        ):
            if re.sub(r"\s+", "", match.group(2)).lower() == target:
                return match.group(1)
        return None

    def hook_path(self) -> str:
        return USER_HOOK if os.path.isdir(CAELESTIA_DIR) else FALLBACK_HOOK

    def is_installed(self) -> bool:
        try:
            with open(self.hook_path(), "r", encoding="utf-8") as fh:
                return BEGIN in fh.read()
        except OSError:
            return False

    def supports_var_override(self) -> bool:
        return os.path.isdir(CAELESTIA_DIR) and os.path.exists(VARIABLES_LUA)

    # ---- runtime binding ----------------------------------------------

    def register_runtime(self, key: str = DEFAULT_KEY) -> None:
        """Bind for this session only; discarded by `hyprctl reload`.

        Skipped when the key is already taken, so launching the menu never
        silently doubles up on someone else's shortcut.
        """
        if self.existing_binds(key):
            return
        hypr.eval_lua(f'hl.bind("{key}", hl.dsp.exec_cmd("{self.binary} menu"))')

    # ---- persistent install -------------------------------------------

    def preview(
        self, key: str = DEFAULT_KEY, lid: bool = True
    ) -> tuple[str, str, str | None]:
        """Return (hook path, block text, conflicting variable name)."""
        return self.hook_path(), _block(self.binary, key, lid), self.conflict_variable(key)

    def install(
        self,
        key: str = DEFAULT_KEY,
        lid: bool = True,
        relocate: bool = True,
    ) -> list[str]:
        """Append the managed block; caller must already have consent."""
        notes: list[str] = []

        if relocate:
            var = self.conflict_variable(key)
            if var:
                notes.append(self._relocate_variable(var))

        path = self.hook_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)

        existing = ""
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                existing = fh.read()
            if BEGIN in existing:
                notes.append(f"keybind block already present in {path}")
                return notes
            notes.append(f"backed up {path} -> {self._backup(path)}")

        prefix = "\n" if existing and not existing.endswith("\n\n") else ""
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(prefix + _block(self.binary, key, lid))
        notes.append(f"installed keybind block in {path}")
        return notes

    def _relocate_variable(self, var: str) -> str:
        """Move a clashing Caelestia keybind via the hypr-vars.lua override."""
        os.makedirs(CAELESTIA_DIR, exist_ok=True)
        try:
            with open(VARS_HOOK, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            text = "return {}\n"

        if var in text:
            return f"{var} is already overridden in {VARS_HOOK}; left as-is"

        self._backup(VARS_HOOK) if os.path.exists(VARS_HOOK) else None
        entry = f'    {var} = "{RELOCATE_TO}", {VARS_MARK}\n'

        if re.search(r"return\s*\{\s*\}", text):
            new = re.sub(
                r"return\s*\{\s*\}", "return {\n" + entry + "}", text, count=1
            )
        elif re.search(r"return\s*\{", text):
            new = re.sub(r"(return\s*\{\s*\n?)", r"\1" + entry, text, count=1)
        else:
            new = text.rstrip("\n") + "\n\nreturn {\n" + entry + "}\n"

        with open(VARS_HOOK, "w", encoding="utf-8") as fh:
            fh.write(new)
        return f"moved {var} to {RELOCATE_TO} in {VARS_HOOK}"

    def uninstall(self) -> list[str]:
        notes: list[str] = []
        path = self.hook_path()

        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                lines = fh.readlines()
            if any(line.startswith(BEGIN) for line in lines):
                notes.append(f"backed up {path} -> {self._backup(path)}")
                out, skipping = [], False
                for line in lines:
                    if line.startswith(BEGIN):
                        skipping = True
                        continue
                    if line.startswith(END):
                        skipping = False
                        continue
                    if not skipping:
                        out.append(line)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.writelines("".join(out).rstrip("\n") + "\n" if out else "")
                notes.append(f"removed keybind block from {path}")
            else:
                notes.append(f"no winp block in {path}")
        else:
            notes.append(f"{path} does not exist")

        # Undo the variable relocation, but only the line we wrote.
        if os.path.exists(VARS_HOOK):
            with open(VARS_HOOK, "r", encoding="utf-8") as fh:
                lines = fh.readlines()
            kept = [line for line in lines if VARS_MARK not in line]
            if len(kept) != len(lines):
                notes.append(f"backed up {VARS_HOOK} -> {self._backup(VARS_HOOK)}")
                with open(VARS_HOOK, "w", encoding="utf-8") as fh:
                    fh.writelines(kept)
                notes.append(f"restored the original keybind in {VARS_HOOK}")
        return notes

    @staticmethod
    def _backup(path: str) -> str:
        dest = f"{path}.winp-backup-{time.strftime('%Y%m%d%H%M%S')}"
        shutil.copy2(path, dest)
        return dest


def _self_path() -> str:
    candidate = shutil.which("winp")
    if candidate:
        return candidate
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "bin", "winp")
