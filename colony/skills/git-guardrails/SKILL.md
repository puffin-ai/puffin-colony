---
name: git-guardrails
description: Set up a Claude Code hook that refuses destructive git commands, such as a force push, a push to the base branch, reset --hard, clean -f or branch -D, before they run. Use when the person wants git safety hooks, or wants agents kept from destroying work with git.
---

# Git guardrails

Its name and structure follow Matt Pocock's skill of the same name in https://github.com/mattpocock/skills, MIT licence, copyright (c) 2026 Matt Pocock. The full notice is in THIRD-PARTY-NOTICES, shipped with Puffin Colony.

A PreToolUse hook reads each Bash call before it runs, and exit code 2 refuses it. This one refuses:

- a force push: `--force`, `-f`, `--force-with-lease`, or a `+` refspec
- a push to the base branch, `base` in `.colony/colony.toml`
- `git reset --hard`
- `git clean -f`
- `git branch -D`
- `git checkout .` and `git restore .`, which drop every change

A builder's push of its own branch, `git push -u origin HEAD:refs/heads/<builder>/<card>`, still runs. It is the one form Colony's own push guard allows ([safety.md](https://github.com/puffin-ai/puffin-colony/blob/main/docs/safety.md#the-push-guard)).

## Steps

1. **Ask the scope**, as a question with the default: this repo only, in `.claude/` (the default), or every repo on this computer, in `~/.claude/`.
2. **Write the script** below to `.claude/hooks/git_guard.py`, or `~/.claude/hooks/git_guard.py`, and make it executable.
3. **Add the hook** to `.claude/settings.json`, or `~/.claude/settings.json`. Merge it into the `hooks.PreToolUse` list, and keep every key and hook already there:

       {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/git_guard.py\""}]}

   For the personal scope, the command is `python3 ~/.claude/hooks/git_guard.py`.
4. **Ask about the list**: does the person want a pattern added or removed? Edit `BLOCKED` to match.
5. **Verify it.** Write a test call to a file, because a guard reads the whole command line, then run `python3 .claude/hooks/git_guard.py < call.json` for each case: `{"tool_input": {"command": "git push --force origin x"}}` and `{"tool_input": {"command": "git push origin HEAD:refs/heads/main"}}`, with your base for `main`, must each exit 2 with a refusal on stderr, and `{"tool_input": {"command": "git push -u origin HEAD:refs/heads/builder-1/12"}}` must exit 0. Quote the results.

## The script

```python
#!/usr/bin/env python3
"""Refuse destructive git commands before Claude Code runs them: exit 2, with the reason on stderr."""
import json
import os
import re
import sys
import tomllib
from pathlib import Path

BLOCKED = [
    (r"\bpush\b.*(\s--force\b|\s--force-with-lease\b|\s-f\b|\s\+\S)", "a force push"),
    (r"\breset\b.*\s--hard\b", "git reset --hard"),
    (r"\bclean\b.*\s-[a-zA-Z]*f", "git clean -f"),
    (r"\bbranch\b.*\s-D\b", "git branch -D"),
    (r"\b(checkout|restore)\b(\s+--)?\s+\.(\s|$)", "dropping every change"),
]


def base_branch() -> str:
    config = Path(os.environ.get("CLAUDE_PROJECT_DIR", ".")) / ".colony" / "colony.toml"
    try:
        return tomllib.loads(config.read_text())["project"]["base"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return "main"


def main() -> int:
    try:
        command = json.load(sys.stdin)["tool_input"]["command"]
    except (ValueError, KeyError, TypeError):
        return 0
    base = re.escape(base_branch())
    rules = BLOCKED + [(rf"\bpush\b.*(?:[\s:]|refs/heads/){base}(\s|$)", "a push to the base branch")]
    for part in re.split(r"&&|\|\||;|\n", command):
        if not re.search(r"\bgit\b", part):
            continue
        for pattern, what in rules:
            if re.search(pattern, part):
                sys.stderr.write(f"git guard: refused {what}. Ask the lead, who asks the person.\n")
                return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
```
