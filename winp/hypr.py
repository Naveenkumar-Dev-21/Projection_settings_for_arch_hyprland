"""Hyprland IPC layer.

This module is the ONLY place that talks to the compositor. It deliberately
avoids `hyprctl keyword` and legacy `hyprctl dispatch`, because neither works
when Hyprland is configured with the Lua (non-legacy) parser:

    $ hyprctl keyword monitor "eDP-1,preferred,auto,1"
    keyword can't work with non-legacy parsers. Use eval.

Everything therefore goes through `hyprctl eval '<lua>'`, which drives the same
`hl.*` API the user's own hyprland.lua uses.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
from dataclasses import dataclass

HYPRCTL = shutil.which("hyprctl")


class HyprError(RuntimeError):
    pass


class NotHyprland(HyprError):
    pass


@dataclass(frozen=True)
class Compositor:
    """Result of compositor detection."""

    name: str
    version: str
    session_type: str
    instance: str
    lua_config: bool

    @property
    def supported(self) -> bool:
        return self.name == "Hyprland"


def _run(args: list[str], timeout: float = 5.0) -> str:
    if not HYPRCTL:
        raise NotHyprland("hyprctl not found in PATH")
    try:
        proc = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise HyprError(f"hyprctl timed out: {' '.join(args)}") from exc
    if proc.returncode != 0:
        raise HyprError(proc.stderr.strip() or proc.stdout.strip() or "hyprctl failed")
    return proc.stdout


def detect_compositor() -> Compositor:
    """Identify the running compositor without assuming it is Hyprland."""
    session = os.environ.get("XDG_SESSION_TYPE", "unknown")
    instance = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")

    if not instance or not HYPRCTL:
        name = desktop.split(":")[0] or "unknown"
        return Compositor(name, "", session, "", False)

    version = ""
    try:
        first = _run([HYPRCTL, "version"]).splitlines()
        if first:
            version = first[0].strip()
    except HyprError:
        pass

    lua = any(
        os.path.exists(os.path.expanduser(p))
        for p in ("~/.config/hypr/hyprland.lua",)
    )
    return Compositor("Hyprland", version, session, instance, lua)


def version_tuple() -> tuple[int, ...]:
    """Parse `Hyprland 0.56.2 built from ...` into (0, 56, 2)."""
    comp = detect_compositor()
    for token in comp.version.split():
        parts = token.lstrip("v").split(".")
        if parts and all(p.isdigit() for p in parts) and len(parts) >= 2:
            return tuple(int(p) for p in parts)
    return ()


def monitors(include_disabled: bool = False) -> list[dict]:
    """Return `hyprctl monitors -j`, optionally including disabled heads."""
    args = [HYPRCTL, "monitors"]
    if include_disabled:
        args.append("all")
    args.append("-j")
    raw = _run(args)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HyprError(f"could not parse monitors JSON: {exc}") from exc
    if not isinstance(data, list):
        raise HyprError("unexpected monitors payload")
    return data


def eval_lua(code: str) -> str:
    """Run Lua in the compositor's config context.

    `hyprctl eval` exits 0 even on Lua errors and reports them on stdout, so we
    inspect the text rather than trusting the return code.
    """
    out = _run([HYPRCTL, "eval", code]).strip()
    if out.startswith("error:") or "unknown field" in out:
        raise HyprError(out)
    return out


def dispatch(lua_expr: str) -> str:
    """Dispatch via the Lua form, e.g. dispatch('hl.dsp.dpms(\"on\")')."""
    out = _run([HYPRCTL, "dispatch", lua_expr]).strip()
    if out.startswith("error:"):
        raise HyprError(out)
    return out


def reload() -> None:
    """Re-read the user's config.

    This is our strongest safety primitive: it discards every runtime change
    made through `eval` and restores exactly what the user has on disk.
    """
    _run([HYPRCTL, "reload"], timeout=10.0)


def notify(message: str, color: str = "rgb(33ccff)", ms: int = 2500) -> None:
    """Best-effort on-screen notification; never raises."""
    try:
        _run([HYPRCTL, "notify", "-1", str(ms), color, message])
    except (HyprError, NotHyprland):
        pass


def event_socket() -> socket.socket:
    """Connect to Hyprland's event stream (.socket2.sock)."""
    instance = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not instance:
        raise NotHyprland("HYPRLAND_INSTANCE_SIGNATURE is not set")
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    path = os.path.join(runtime, "hypr", instance, ".socket2.sock")
    if not os.path.exists(path):
        raise HyprError(f"event socket missing: {path}")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(path)
    return sock
