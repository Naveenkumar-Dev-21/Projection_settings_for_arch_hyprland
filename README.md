# winp — Windows-style display projection for Hyprland

`SUPER + P` opens a Windows 11-style projection picker: **PC screen only**,
**Duplicate**, **Extend**, **Second screen only**.

Built and verified on Arch Linux with Hyprland 0.56.2 (Wayland) and Caelestia
dotfiles using Hyprland's **Lua** config parser.

## Requirements

* **Hyprland** (Wayland session with `hyprctl` and Lua `eval` support)
* **Python 3.10+**
* **GTK 4** and **PyGObject** (`python-gobject` / `PyGObject`)

## Installation

Clone the repository and run the installer:

```bash
git clone https://github.com/Naveenkumar-Dev-21/Projection_settings_for_arch_hyprland.git
cd Projection_settings_for_arch_hyprland
./install.sh
```

`install.sh` runs `winp doctor`, symlinks `bin/winp` to `~/.local/bin/winp`,
and installs the `SUPER + P` keybind and lid/hotplug hooks.

You can also install the Python package directly with pip:

```bash
pip install .
```

To verify your environment at any time, run:

```bash
winp doctor
```

## Shortcuts

| Key | Action |
|-----|--------|
| `SUPER + P` | open the projection picker |
| `↑` / `↓` | move between modes |
| `←` / `→` | cycle the second screen's side (on Extend) |
| `1`–`4` | apply a mode directly |
| `Enter` | apply the selected mode |
| `R` | restore the previous configuration |
| `Esc` | close |
| `SUPER + SHIFT + P` | pin window — moved here from `SUPER + P` if Caelestia's pin bind conflicted |

## CLI

```text
winp                      # same as `winp menu`
winp status               # compositor + monitor report
winp doctor               # check this system is supported
winp pc-only | duplicate | second-only
winp extend --position right|left|above|below
winp restore              # undo the last change
winp history              # saved configurations
winp watch                # hotplug/disconnect watcher
winp install-keybind      # persist keybind + lid/watcher hooks
winp unbind               # remove everything added to your config
```

## Why `hyprctl eval`, not `hyprctl keyword`

Under Hyprland's Lua parser, legacy `hyprctl keyword` and `hyprctl dispatch`
calls are rejected:

```text
$ hyprctl keyword monitor "eDP-1,preferred,auto,1"
keyword can't work with non-legacy parsers. Use eval.
```

Every monitor change therefore goes through `hyprctl eval 'hl.monitor{...}'` —
the same API `hyprland.lua` uses. Field names were confirmed by probing (the API
rejects unknown fields): `output`, `mode`, `position`, `scale`, `disabled`,
`mirror`, `transform`, `vrr`, `bitdepth`. `position` must use `"1920x0"`; the
space-separated form is refused.

`kanshi` and `wlr-randr` are deliberately unused.

## Safety

* Every change is snapshotted to `~/.local/state/winp/snapshots.json` first.
* After applying, the topology is re-read and checked. If the result does not
  match the requested plan, it rolls back automatically — restoring the snapshot,
  then `hyprctl reload`, then forcing the internal panel on.
* Runtime changes are never written to disk, so `hyprctl reload` always returns
  to your own config.
* **FALLBACK is not a screen.** When no real output is lit, Hyprland
  synthesizes a dummy monitor named `FALLBACK`. Counting it as a live display
  is what makes a laptop go black on unplug, so it is filtered out everywhere.
* `winp watch` re-enables the built-in panel whenever no real output is active.

## Config Integration

`winp install-keybind` (and `install.sh`) only writes to user hook files,
backing them up first:

* `~/.config/caelestia/hypr-user.lua` — adds the `winp` block (keybind, lid
  handlers, watcher autostart), or falls back to `~/.config/hypr/winp.lua` if
  Caelestia is not present.
* `~/.config/caelestia/hypr-vars.lua` — moves `kbPinWindow` to
  `SUPER + SHIFT + P` when `SUPER + P` is already bound, because Hyprland runs
  *every* bind registered for a key.

`hyprland.lua` itself is untouched, and `winp unbind` reverses all changes.

## Layout

```text
bin/winp                    CLI launcher
winp/hypr.py                compositor IPC (the only module that shells out)
winp/detector.py            DisplayDetector
winp/monitor_config.py      MonitorConfiguration + mode maths
winp/mode_manager.py        DisplayModeManager — the four modes
winp/backup.py              ConfigurationBackup
winp/rollback.py            RollbackManager
winp/state.py               per-monitor memory
winp/ui.py                  DisplayUI (GTK4)
winp/hotkey.py              HotkeyManager
winp/daemon.py              hotplug + lid handling
tests/                      unit tests (no compositor required)
.github/workflows/tests.yml GitHub Actions CI
```

## Tests

Run the full test suite (no running Hyprland compositor required):

```bash
python3 -m unittest discover -s tests -t tests -v
```

## License

[MIT](LICENSE)
