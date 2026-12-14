#!/usr/bin/env python3
"""Add (or remove) Hotaru's hook entries in the agent CLI config files.

Both CLIs keep unrelated settings in the same files, so this merges entries in
place rather than writing a fresh config. Every file is backed up before it is
touched, and the result is re-parsed before being saved so a bug here can't
leave you with a config your agent refuses to load.

    python3 wire_hooks.py            # install
    python3 wire_hooks.py --remove   # uninstall

Claude Code is wired wherever CLAUDE_CONFIG_DIR points, or ~/.claude. Run it
again with CLAUDE_CONFIG_DIR set to wire another Claude Code config too.

The two CLIs disagree on shape. cursor-agent takes a flat list of hook
definitions per event; Claude Code wraps them in an extra matcher object.
"""

import json
import os
import shutil
import sys
import time

REPORTER = os.path.expanduser("~/.hotaru/report.py")

CURSOR_CONFIG = os.path.expanduser("~/.cursor/hooks.json")
CLAUDE_DIR = os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
CLAUDE_CONFIG = os.path.join(CLAUDE_DIR, "settings.json")

# sessionStart and stop both mean "not working"; the busy events bracket a turn.
CURSOR_EVENTS = ["sessionStart", "beforeSubmitPrompt", "preToolUse", "stop", "sessionEnd"]
# PermissionRequest and Notification flag a dialog waiting on you; PostToolUse
# clears it once the tool is approved.
CLAUDE_EVENTS = [
    "SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
    "PermissionRequest", "Notification", "Stop", "SessionEnd",
]

TIMEOUT = 5


def load(path: str) -> dict:
    try:
        with open(path) as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as exc:
        sys.exit(f"error: {path} is not valid JSON ({exc}); fix or move it first")


def save(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        backup = f"{path}.hotaru-backup-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(path, backup)
        print(f"  backed up {os.path.basename(path)} -> {os.path.basename(backup)}")

    body = json.dumps(data, indent=2) + "\n"
    json.loads(body)  # refuse to write anything we can't read back
    with open(path, "w") as handle:
        handle.write(body)


def is_ours(entry: dict) -> bool:
    """True for a hook definition pointing at Hotaru's reporter, in either shape."""
    if not isinstance(entry, dict):
        return False
    if "report.py" in str(entry.get("command", "")) and ".hotaru" in str(entry.get("command", "")):
        return True
    return any(is_ours(nested) for nested in entry.get("hooks", []) or [])


def wire_cursor(remove: bool) -> None:
    config = load(CURSOR_CONFIG)
    if not config and remove:
        return

    config.setdefault("version", 1)
    hooks = config.setdefault("hooks", {})

    for event in CURSOR_EVENTS:
        existing = [e for e in hooks.get(event, []) if not is_ours(e)]
        if not remove:
            existing.append({"command": f"{REPORTER} cursor", "timeout": TIMEOUT})
        if existing:
            hooks[event] = existing
        else:
            hooks.pop(event, None)

    if remove and not hooks:
        config.pop("hooks", None)

    save(CURSOR_CONFIG, config)
    print(f"  {'removed from' if remove else 'wired'} {CURSOR_CONFIG}")


def wire_claude(remove: bool) -> None:
    config = load(CLAUDE_CONFIG)
    if not config and remove:
        return

    hooks = config.setdefault("hooks", {})

    for event in CLAUDE_EVENTS:
        existing = [e for e in hooks.get(event, []) if not is_ours(e)]
        if not remove:
            existing.append(
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{REPORTER} claude",
                            "timeout": TIMEOUT,
                        }
                    ]
                }
            )
        if existing:
            hooks[event] = existing
        else:
            hooks.pop(event, None)

    if remove and not hooks:
        config.pop("hooks", None)

    save(CLAUDE_CONFIG, config)
    print(f"  {'removed from' if remove else 'wired'} {CLAUDE_CONFIG}")


def main() -> None:
    remove = "--remove" in sys.argv[1:]

    if not remove and not os.path.exists(REPORTER):
        sys.exit(f"error: {REPORTER} not found; run install.sh instead")

    # Only touch a CLI that is actually present, so this doesn't create config
    # directories for tools you don't use.
    if os.path.isdir(os.path.expanduser("~/.cursor")) or os.path.exists(CURSOR_CONFIG):
        wire_cursor(remove)
    else:
        print("  skipped cursor-agent (no ~/.cursor)")

    if os.path.isdir(CLAUDE_DIR) or os.path.exists(CLAUDE_CONFIG):
        wire_claude(remove)
    else:
        print(f"  skipped Claude Code (no {CLAUDE_DIR})")


if __name__ == "__main__":
    main()
