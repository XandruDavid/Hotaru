#!/usr/bin/env python3
"""Hotaru — menu bar indicator for CLI agent sessions.

Reads the per-session state files written by ~/.hotaru/report.py and renders
one firefly: red while any session is thinking, green when they are all free.

Hooks nudge SwiftBar on every state change, so the poll interval in the filename
exists only to age out sessions whose process died without firing sessionEnd.

Palette matches ~/.claude/statusline.py and ~/.config/starship.toml.
"""

# <xbar.title>Hotaru</xbar.title>
# <xbar.version>v1.0</xbar.version>
# <xbar.desc>Shows whether CLI agent sessions are thinking or free.</xbar.desc>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>

import json
import os
import time

FUJI_GRAY = "#727169"
SUMI_INK4 = "#54546D"
SPRING_GREEN = "#98BB6C"
SAMURAI_RED = "#E82424"

SESSIONS = os.path.join(os.path.expanduser("~"), ".hotaru", "sessions")

DOT = "\u25cf"  # ● filled, takes the state colour
EMPTY_DOT = "\u25cb"  # ○ hollow, shown when nothing is running

LABEL = {"cursor": "cursor", "claude": "claude"}


STALE_BUSY = 30 * 60  # A session stuck "thinking" this long is a crashed agent.


def alive(pid: object) -> bool:
    """Whether the agent process still exists, so dead sessions can be reaped."""
    if not isinstance(pid, int) or pid <= 1:
        return True  # Ancestry was unresolvable; trust the state file instead.
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return True
    return True


def short_model(model: str) -> str:
    """Drop provider routing prefixes like `vertex_ai.anthropic.`."""
    return model.rsplit(".", 1)[-1] if "." in model else model


def duration(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    if s < 86400:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m"
    return f"{s // 86400}d{(s % 86400) // 3600}h"


def load() -> list[dict]:
    try:
        names = os.listdir(SESSIONS)
    except OSError:
        return []

    found = []
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(SESSIONS, name)
        try:
            with open(path) as handle:
                record = json.load(handle)
        except Exception:
            continue
        if not isinstance(record, dict):
            continue
        stuck = record.get("state") == "busy" and (
            time.time() - float(record.get("updated") or 0) > STALE_BUSY
        )
        if not alive(record.get("pid")) or stuck:
            try:
                os.remove(path)
            except OSError:
                pass
            continue
        found.append(record)

    # Busy first, then longest-waiting, so the session wanting attention is top.
    found.sort(key=lambda r: (r.get("state") != "busy", r.get("changed", 0)))
    return found


def main() -> None:
    sessions = load()
    busy = [s for s in sessions if s.get("state") == "busy"]
    now = time.time()

    # A text bullet coloured with `color` rather than an `sfimage`: SwiftBar
    # renders sfimage as a template image, which forces it monochrome white.
    if not sessions:
        print(f"{EMPTY_DOT} | color={SUMI_INK4} size=14")
        print("---")
        print(f"No agent sessions | color={FUJI_GRAY}")
    else:
        color = SAMURAI_RED if busy else SPRING_GREEN
        if len(sessions) == 1:
            badge = ""
        elif busy and len(busy) != len(sessions):
            badge = f" {len(busy)}/{len(sessions)}"  # thinking out of total
        else:
            badge = f" {len(sessions)}"
        print(f"{DOT}{badge} | color={color} size=14")
        print("---")

        for record in sessions:
            thinking = record.get("state") == "busy"
            dot = SAMURAI_RED if thinking else SPRING_GREEN
            tool = LABEL.get(record.get("tool", ""), record.get("tool") or "agent")
            cwd = record.get("cwd") or ""
            project = os.path.basename(cwd.rstrip("/")) or cwd or "unknown"
            state = "thinking" if thinking else "free"
            held = duration(now - float(record.get("changed") or now))

            print(f"{DOT} {tool} · {project} · {state} {held} | color={dot}")
            if cwd:
                print(f"--{cwd} | color={FUJI_GRAY}")
            age = duration(now - float(record.get("started") or now))
            model = short_model(str(record.get("model") or ""))
            detail = f"session {age}" + (f" · {model}" if model else "")
            print(f"--{detail} | color={FUJI_GRAY}")

    print("---")
    print("Refresh | refresh=true")


if __name__ == "__main__":
    main()
