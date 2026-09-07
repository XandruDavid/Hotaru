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

import glob
import json
import os
import time
from typing import Optional

FUJI_GRAY = "#727169"
SUMI_INK4 = "#54546D"
SPRING_GREEN = "#98BB6C"
SAMURAI_RED = "#E82424"

SESSIONS = os.path.join(os.path.expanduser("~"), ".hotaru", "sessions")
PROJECTS = os.path.join(os.path.expanduser("~"), ".cursor", "projects")

DOT = "\u25cf"  # ● filled, takes the state colour
EMPTY_DOT = "\u25cb"  # ○ hollow, shown when nothing is running

LABEL = {"cursor": "cursor", "claude": "claude"}

INDENT = "    "  # Detail lines sit under the session title, not in a submenu.
DETAIL_SIZE = 12
GAP_SIZE = 5  # Height of the blank item separating one session from the next.


STALE_BUSY = 30 * 60  # A session stuck "thinking" this long is a crashed agent.

# The sentinel lives on the last line and is well under 100 bytes. Reading only
# the tail keeps the cost flat as transcripts grow into the megabytes.
TAIL_BYTES = 8192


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


def tilde(path: str) -> str:
    """Abbreviate the home directory so paths fit the dropdown without wrapping."""
    home = os.path.expanduser("~")
    if path == home:
        return "~"
    if path.startswith(home + os.sep):
        return "~" + path[len(home) :]
    return path


def detail(text: str) -> str:
    """A dimmed line indented under its session title.

    SwiftBar strips leading whitespace unless `trim` is explicitly disabled, which
    is what makes flat indentation possible here instead of a `--` submenu.
    """
    return f"{INDENT}{text} | color={FUJI_GRAY} size={DETAIL_SIZE} trim=false"


def duration(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    if s < 86400:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m"
    return f"{s // 86400}d{(s % 86400) // 3600}h"


def transcript(record: dict) -> str:
    """Path to the session's JSONL transcript, or "" if there isn't one.

    report.py stores the path the hook payload handed it. Sessions that were
    already running when it started doing so are found by id instead.
    """
    recorded = record.get("transcript_path")
    if recorded and os.path.exists(recorded):
        return str(recorded)
    key = str(record.get("session_id") or "")
    if not key or os.sep in key:
        return ""
    hits = glob.glob(os.path.join(PROJECTS, "*", "agent-transcripts", key, key + ".jsonl"))
    return hits[0] if hits else ""


def finished(path: str) -> Optional[bool]:
    """Whether the transcript's last record is the end-of-turn sentinel.

    This is the one authority on turn state that doesn't depend on a hook having
    fired. cursor rewrites the whole transcript each turn and closes it with
    `turn_ended`, so the final line answers "is this session still working?"
    directly — which the hook trail cannot, since `stop` is not guaranteed and
    subagents never emit it at all. None means the file could not be read.
    """
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - TAIL_BYTES))
            tail = handle.read()
    except OSError:
        return None
    lines = [line for line in tail.splitlines() if line.strip()]
    if not lines:
        return None
    try:
        return json.loads(lines[-1]).get("type") == "turn_ended"
    except Exception:
        # A final line too long for the window, or a transcript caught partway
        # through being rewritten. Either way the agent is mid-turn.
        return False


def reconcile(record: dict) -> None:
    """Overwrite the hook-reported state with what the transcript shows."""
    path = transcript(record)
    if not path:
        return
    done = finished(path)
    if done is None:
        return
    state = "idle" if done else "busy"
    if state != record.get("state"):
        # A missed hook. The transcript was last written when the turn actually
        # changed hands, so its mtime dates the state better than the stale
        # record does, and the dropdown shows how long ago that really was.
        try:
            record["changed"] = os.path.getmtime(path)
        except OSError:
            pass
    record["state"] = state


def outranks(record: dict, held: dict) -> bool:
    """Whether `record` is the better claim to the one row a process is given.

    report.py flags anything it only ever saw make tool calls as a subagent, but
    records written before it did so carry no flag, so age breaks the tie: the
    top-level session is running before it can spawn anything.
    """
    if bool(record.get("subagent")) != bool(held.get("subagent")):
        return not record.get("subagent")
    return float(record.get("started") or 0) < float(held.get("started") or 0)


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

        reconcile(record)

        # Only sessions the transcript can't speak for can still be stuck, since
        # a reconciled one is idle the moment its turn ends.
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

    # One agent process is one session, so any record sharing a pid belongs to a
    # Task subagent running inside it. Keeping a single row per process stops a
    # parent from sprouting an extra row per subagent it spawns, each of which
    # would otherwise linger: a subagent is never the subject of a `stop`.
    owner: dict[int, dict] = {}
    ungrouped = []
    for record in found:
        pid = record.get("pid")
        if not isinstance(pid, int) or pid <= 1:
            ungrouped.append(record)  # Ancestry never resolved; can't group on it.
            continue
        held = owner.get(pid)
        if held is None or outranks(record, held):
            owner[pid] = record
    found = ungrouped + list(owner.values())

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

        for index, record in enumerate(sessions):
            if index:
                print(f" | size={GAP_SIZE} trim=false")

            thinking = record.get("state") == "busy"
            dot = SAMURAI_RED if thinking else SPRING_GREEN
            tool = LABEL.get(record.get("tool", ""), record.get("tool") or "agent")
            cwd = record.get("cwd") or ""
            project = os.path.basename(cwd.rstrip("/")) or cwd or "unknown"
            state = "thinking" if thinking else "free"
            held = duration(now - float(record.get("changed") or now))

            print(f"{DOT} {tool} · {project} · {state} {held} | color={dot}")
            if cwd:
                print(detail(tilde(cwd)))
            age = duration(now - float(record.get("started") or now))
            model = short_model(str(record.get("model") or ""))
            print(detail(f"session {age}" + (f" · {model}" if model else "")))

    print("---")
    print("Refresh | refresh=true")


if __name__ == "__main__":
    main()
