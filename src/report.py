#!/usr/bin/env python3
"""Record agent CLI session state for the Hotaru menu bar indicator.

Runs as a hook from cursor-agent and Claude Code. Reads the hook payload from
stdin and maintains one JSON file per session under sessions/.

This sits in the agent's critical path, so every failure is swallowed and the
exit status is always 0 with empty stdout: a broken indicator must never block
or alter an agent. Nothing here may be slow either, so the only subprocess is
the SwiftBar nudge, and that fires on state transitions rather than every event.
"""

import json
import os
import re
import subprocess
import sys
import time

# Hooks are spawned through a short-lived shell, so the immediate parent dies
# straight away and is useless for liveness. The owning agent process is found
# by walking up the ancestry until one of these matches.
AGENT_PROC = re.compile(r"(cursor-agent|/agent$|/claude$|\bclaude\b|/node$)")
# Anything at or above these is the surrounding terminal, not the agent.
TERMINAL_PROC = re.compile(r"(ghostty|iterm|kitty|alacritty|wezterm|Terminal|tmux|login|launchd)", re.I)

HOME = os.path.expanduser("~")
HOTARU = os.path.join(HOME, ".hotaru")
SESSIONS = os.path.join(HOTARU, "sessions")
EVENTS = os.path.join(HOTARU, "events.log")
PLUGIN_NAME = "hotaru"

# cursor-agent emits camelCase event names, Claude Code PascalCase. Both are
# matched here so one reporter serves both CLIs.
BUSY = {"beforeSubmitPrompt", "preToolUse", "UserPromptSubmit", "PreToolUse", "PostToolUse"}
IDLE = {"stop", "sessionStart", "Stop", "SessionStart"}
GONE = {"sessionEnd", "SessionEnd"}
# Blocked on the human: a permission dialog is up. PostToolUse (approved) or
# UserPromptSubmit (rejected, then redirected) moves the session back to busy.
WAITING = {"PermissionRequest"}
# Notification types that also mean a dialog is waiting on the human.
WAITING_NOTICES = {"permission_prompt", "elicitation_dialog"}
# Tools whose PreToolUse means a question is about to be put to the human.
ASKING_TOOLS = {"AskUserQuestion", "ExitPlanMode"}

# Only a top-level session is started, prompted and stopped. A Task subagent
# runs inside its parent's process and announces itself with nothing but tool
# calls, which is the one thing that tells the two apart: the payloads are
# otherwise identical, down to each having its own transcript.
TOPLEVEL = BUSY - {"preToolUse", "PreToolUse", "PostToolUse"} | IDLE

UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


def which_tool(event: str) -> str:
    """Fallback when no argument is passed: cursor events are camelCase."""
    if event[:1].isupper():
        return "claude"
    if event:
        return "cursor"
    return "agent"


def session_key(payload: dict) -> str:
    for field in ("session_id", "conversation_id", "chat_id"):
        value = payload.get(field)
        if value:
            return UNSAFE.sub("_", str(value))[:120]
    # No id in the payload: fall back to the agent process itself, which still
    # gives one stable file per running session.
    return f"pid-{os.getppid()}"


def session_cwd(payload: dict) -> str:
    roots = payload.get("workspace_roots")
    if isinstance(roots, list) and roots:
        return str(roots[0])
    for field in ("cwd", "workspace_root", "project_root"):
        value = payload.get(field)
        if value:
            return str(value)
    return ""


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except Exception:
        return True
    return True


def agent_pid() -> tuple[int, str]:
    """Find the long-lived agent process that owns this hook invocation.

    Returns (pid, trace). pid is 0 when the ancestry can't be resolved, which
    the plugin treats as "don't reap on liveness" rather than as a dead session.
    """
    try:
        out = subprocess.run(
            ["ps", "-Ao", "pid=,ppid=,comm="],
            capture_output=True,
            text=True,
            timeout=4,
        ).stdout
    except Exception:
        return 0, "ps-failed"

    parent: dict[int, int] = {}
    name: dict[int, str] = {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        parent[pid] = ppid
        name[pid] = parts[2]

    trace = []
    current = os.getppid()
    for _ in range(12):
        if current <= 1:
            break
        comm = name.get(current, "?")
        trace.append(f"{current}:{os.path.basename(comm)}")
        if TERMINAL_PROC.search(comm):
            break
        if AGENT_PROC.search(comm):
            return current, ">".join(trace)
        current = parent.get(current, 0)

    return 0, ">".join(trace) or "unresolved"


def log_event(line: str) -> None:
    """Append-only trace so it is obvious which hooks a CLI actually fires."""
    try:
        os.makedirs(HOTARU, exist_ok=True)
        if os.path.exists(EVENTS) and os.path.getsize(EVENTS) > 256_000:
            os.replace(EVENTS, EVENTS + ".1")
        stamp = time.strftime("%H:%M:%S")
        with open(EVENTS, "a") as handle:
            handle.write(f"{stamp} {line}\n")
    except Exception:
        pass


def nudge_swiftbar() -> None:
    """Repaint immediately instead of waiting for the next poll."""
    subprocess.Popen(
        ["open", "-g", f"swiftbar://refreshplugin?name={PLUGIN_NAME}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def main() -> None:
    try:
        raw = sys.stdin.read()
    except Exception:
        return
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    event = str(payload.get("hook_event_name") or "")
    tool = sys.argv[1] if len(sys.argv) > 1 else which_tool(event)
    key = session_key(payload)
    path = os.path.join(SESSIONS, f"{tool}-{key}.json")

    if event in GONE:
        log_event(f"{tool} {event} key={key} -> removed")
        try:
            os.remove(path)
        except OSError:
            pass
        nudge_swiftbar()
        return

    if event in WAITING or (
        event == "Notification" and payload.get("notification_type") in WAITING_NOTICES
    ) or (event == "PreToolUse" and payload.get("tool_name") in ASKING_TOOLS):
        state = "waiting"
    elif event in BUSY:
        state = "busy"
    elif event in IDLE:
        state = "idle"
    else:
        return

    os.makedirs(SESSIONS, exist_ok=True)

    try:
        with open(path) as handle:
            previous = json.load(handle)
    except Exception:
        previous = {}

    # Resolving the pid costs one ps call, so reuse the one already recorded
    # while it is still alive rather than walking the tree on every event.
    pid = previous.get("pid") or 0
    if not (isinstance(pid, int) and pid > 1 and pid_alive(pid)):
        pid, trace = agent_pid()
        log_event(f"{tool} {event} key={key} state={state} pid={pid} via {trace}")
    else:
        log_event(f"{tool} {event} key={key} state={state} pid={pid} (cached)")

    now = time.time()
    changed = previous.get("state") != state
    transcript = str(payload.get("transcript_path") or "")
    record = {
        "tool": tool,
        "state": state,
        "session_id": key,
        "cwd": session_cwd(payload) or previous.get("cwd", ""),
        "model": payload.get("model") or previous.get("model", ""),
        "pid": pid,
        "transcript_path": transcript or previous.get("transcript_path", ""),
        # Assume a subagent until proven otherwise, since a tool call is all we
        # may ever see. One top-level event settles it permanently.
        "subagent": previous.get("subagent", True) and event not in TOPLEVEL,
        "started": previous.get("started", now),
        "changed": now if changed else previous.get("changed", now),
        "updated": now,
    }

    # Atomic replace so the plugin never reads a half-written file.
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as handle:
        json.dump(record, handle)
    os.replace(tmp, path)

    if changed:
        nudge_swiftbar()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
