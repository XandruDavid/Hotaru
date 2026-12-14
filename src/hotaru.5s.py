#!/usr/bin/env python3
"""Hotaru — menu bar indicator for CLI agent sessions.

Reads the per-session state files written by ~/.hotaru/report.py and renders
one firefly: yellow while any session needs you, red while any is thinking,
green when they are all free.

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

import base64
import glob
import json
import os
import struct
import time
import zlib
from typing import Optional

FUJI_GRAY = "#727169"
SUMI_INK4 = "#54546D"
SPRING_GREEN = "#98BB6C"
SAMURAI_RED = "#E82424"
RONIN_YELLOW = "#FF9E3B"

STATE = {  # state -> (dot colour, dropdown label)
    "waiting": (RONIN_YELLOW, "needs you"),
    "busy": (SAMURAI_RED, "thinking"),
    "idle": (SPRING_GREEN, "free"),
}

SESSIONS = os.path.join(os.path.expanduser("~"), ".hotaru", "sessions")
CURSOR_PROJECTS = os.path.join(os.path.expanduser("~"), ".cursor", "projects")
CLAUDE_PROJECTS = os.path.join(os.path.expanduser("~"), ".claude", "projects")

DOT = "\u25cf"  # ● filled, used for the dropdown rows

LABEL = {"cursor": "cursor", "claude": "claude"}

INDENT = "    "  # Detail lines sit under the session title, not in a submenu.
DETAIL_SIZE = 12
GAP_SIZE = 5  # Height of the blank item separating one session from the next.


STALE_BUSY = 30 * 60  # A session stuck "thinking" this long is a crashed agent.

# The sentinel lives on the last line and is well under 100 bytes. Reading only
# the tail keeps the cost flat as transcripts grow into the megabytes.
TAIL_BYTES = 8192


# Firefly geometry, following the discrete look of the project's menubar.svg
# mockup: a solid core wrapped in flat translucent bands, not a smooth falloff.
# The mockup's own radii (5.5/9/13) assume the full height of the bar strip is
# usable; macOS caps status item content at NSStatusBar.thickness, so the core
# is opened up from 5.5/13 to stay legible in the height we actually get.
SIZE_PT = 22  # NSStatusBar.system.thickness — the tallest image the bar will draw
CORE = 0.50  # core radius, as a fraction of the image radius
HALO = ((0.75, 0.262), (1.00, 0.100))  # (outer radius, alpha) per flat band
RING = 0.11  # stroke width of the hollow idle dot
SUPERSAMPLE = 3  # samples per axis, per pixel; smooths the band edges only


def _png(rgba: bytes, side: int, dpi: int) -> bytes:
    """Minimal RGBA PNG, so no third-party imaging library is needed.

    The dpi lands in a pHYs chunk, which is what makes macOS treat a 36px
    bitmap as an 18pt image: crisp on retina, correctly sized in the bar.
    """
    raw = b"".join(b"\x00" + rgba[y * side * 4:(y + 1) * side * 4] for y in range(side))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ppm = int(round(dpi / 0.0254))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 6, 0, 0, 0))
            + chunk(b"pHYs", struct.pack(">IIB", ppm, ppm, 1))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def _alpha(t: float, glow: bool, filled: bool) -> float:
    """Coverage at normalised radius `t`, from the dot core outwards.

    The alphas are the mockup's stacked circles flattened into one pass:
    0.10 outer, 0.10 + 0.18*0.90 = 0.262 where the two overlap.
    """
    if t <= CORE:
        return 1.0 if filled or t >= CORE - RING else 0.0
    if not glow:
        return 0.0
    for edge, alpha in HALO:
        if t <= edge:
            return alpha
    return 0.0


def dot_image(color: str, glow: bool = True, filled: bool = True, pt: int = SIZE_PT) -> str:
    """A base64 PNG firefly: coloured core plus halo, for `image=`.

    An `sfimage=` can't do this — no SF Symbol carries a glow layer, and a bare
    sfimage is rendered as a template image, which forces it monochrome. (Colour
    alone would be fine via `sfconfig`; the halo is what needs a real bitmap.)
    """
    red, green, blue = (int(color.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    side = pt * 2  # rendered at 2x, then tagged 144 dpi to land back on `pt`
    radius = side / 2.0
    pixels = bytearray()
    for y in range(side):
        for x in range(side):
            covered = 0.0
            for sy in range(SUPERSAMPLE):
                for sx in range(SUPERSAMPLE):
                    dx = x + (sx + 0.5) / SUPERSAMPLE - radius
                    dy = y + (sy + 0.5) / SUPERSAMPLE - radius
                    covered += _alpha((dx * dx + dy * dy) ** 0.5 / radius, glow, filled)
            pixels += bytes((red, green, blue,
                             int(round(255 * covered / SUPERSAMPLE ** 2))))
    return base64.b64encode(_png(bytes(pixels), side, dpi=144)).decode()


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
    tool = record.get("tool", "")
    if tool == "claude":
        hits = glob.glob(os.path.join(CLAUDE_PROJECTS, "*", key + ".jsonl"))
        return hits[0] if hits else ""
    hits = glob.glob(
        os.path.join(CURSOR_PROJECTS, "*", "agent-transcripts", key, key + ".jsonl")
    )
    if hits:
        return hits[0]
    hits = glob.glob(os.path.join(CLAUDE_PROJECTS, "*", key + ".jsonl"))
    return hits[0] if hits else ""


def tail_lines(path: str) -> Optional[list[dict]]:
    """Parse the last few JSONL records from a transcript."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - TAIL_BYTES))
            tail = handle.read()
    except OSError:
        return None
    records = []
    for line in tail.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except Exception:
            continue
    return records or None


def cursor_finished(records: list[dict]) -> Optional[bool]:
    """cursor closes each turn with a `turn_ended` sentinel on the last line."""
    try:
        return records[-1].get("type") == "turn_ended"
    except Exception:
        # A final line too long for the window, or a transcript caught partway
        # through being rewritten. Either way the agent is mid-turn.
        return False


# Metadata Claude appends after every turn; not part of the conversation itself.
CLAUDE_SKIP = {
    "last-prompt",
    "file-history-snapshot",
    "ai-title",
    "system",
    "attachment",
    "permission-mode",
}


def claude_finished(records: list[dict]) -> Optional[bool]:
    """Claude is free once the last assistant message has stop_reason end_turn."""
    for record in reversed(records):
        kind = record.get("type")
        if kind in CLAUDE_SKIP:
            continue
        message = record.get("message") or {}
        if kind == "assistant" or message.get("role") == "assistant":
            body = message if message.get("role") == "assistant" else record
            stop = body.get("stop_reason")
            if stop is None:
                return False
            return stop == "end_turn"
        if kind == "user":
            return False
    return None


def finished(path: str, tool: str = "") -> Optional[bool]:
    """Whether the transcript shows the session is between turns.

    This is the one authority on turn state that doesn't depend on a hook having
    fired. cursor rewrites the whole transcript each turn and closes it with
    `turn_ended`; Claude appends and ends with a `last-prompt` bookmark after
    the final assistant message, whose stop_reason is end_turn when free. None
    means the file could not be read.
    """
    records = tail_lines(path)
    if not records:
        return None
    last_type = records[-1].get("type")
    if tool == "claude" or last_type == "last-prompt":
        return claude_finished(records)
    if tool == "cursor" or last_type == "turn_ended":
        return cursor_finished(records)
    claude = claude_finished(records)
    if claude is not None:
        return claude
    return cursor_finished(records)


def reconcile(record: dict) -> None:
    """Overwrite the hook-reported state with what the transcript shows."""
    path = transcript(record)
    if not path:
        return
    done = finished(path, str(record.get("tool") or ""))
    if done is None:
        return
    state = "idle" if done else "busy"
    if state == "busy" and record.get("state") == "waiting":
        # A dialog up mid-turn reads as unfinished in the transcript; only the
        # hooks can tell it apart from thinking, so let them keep it.
        return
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
    # A subagent's dialog blocks its parent too, so surface it on the one row.
    for record in found:
        pid = record.get("pid")
        if record.get("state") == "waiting" and owner.get(pid) not in (None, record):
            owner[pid] = {**owner[pid], "state": "waiting", "changed": record.get("changed")}
    found = ungrouped + list(owner.values())

    # Waiting on the human first, then busy, then longest-held within each.
    rank = {"waiting": 0, "busy": 1}
    found.sort(key=lambda r: (rank.get(r.get("state"), 2), r.get("changed", 0)))
    return found


def main() -> None:
    sessions = load()
    waiting = [s for s in sessions if s.get("state") == "waiting"]
    busy = [s for s in sessions if s.get("state") == "busy"]
    now = time.time()

    if not sessions:
        print(f" | image={dot_image(SUMI_INK4, glow=False, filled=False)}")
        print("---")
        print(f"No agent sessions | color={FUJI_GRAY}")
    else:
        color = RONIN_YELLOW if waiting else SAMURAI_RED if busy else SPRING_GREEN
        if len(sessions) == 1:
            badge = ""
        elif waiting:
            badge = f" {len(waiting)}/{len(sessions)}"  # needing you out of total
        elif busy and len(busy) != len(sessions):
            badge = f" {len(busy)}/{len(sessions)}"  # thinking out of total
        else:
            badge = f" {len(sessions)}"
        print(f"{badge} | image={dot_image(color)} color={color} size=14")
        print("---")

        for index, record in enumerate(sessions):
            if index:
                print(f" | size={GAP_SIZE} trim=false")

            dot, state = STATE.get(record.get("state"), STATE["idle"])
            tool = LABEL.get(record.get("tool", ""), record.get("tool") or "agent")
            cwd = record.get("cwd") or ""
            project = os.path.basename(cwd.rstrip("/")) or cwd or "unknown"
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
