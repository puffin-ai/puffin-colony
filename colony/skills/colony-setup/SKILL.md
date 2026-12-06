---
name: colony-setup
description: What a session a person opened does first in a repo that runs Puffin Colony, or should. Use when the person says hi or opens a session without a task in a repo whose CLAUDE.md or AGENTS.md names Puffin Colony, when the first message is join [<lead>], orchestrator [<area>] or o, when a repo has no .colony/colony.toml and they want Colony, or when they ask to set up Puffin Colony.
---

# Colony setup

A session a person opens and types into is a lead, and never asks what it is. Run `colony`, and do what its `Next:` line says.

- **Not set up**, since `.colony/colony.toml` is missing: run `colony setup --print`, and follow the prompt it prints in this session, asking the person its questions here, once. When `colony` is not on PATH, tell the person to install Puffin Colony first, and stop.
- **No lead alive:** `colony` made this session `<person>-main-lead`. Run `colony` commands as it says: as they are when it says this session keeps who it is, else with the env line it printed first. Start `colony wait` in the background within 2 minutes, load the `colony-lead` skill, and study the project before your first plan: read its own source of truth for what the product is and how it is decided, the knowledge vault's pages on the product's vision, its map and its terms, or the README and the docs where there is no vault. Then follow the last line of the briefing `colony` printed.
- **Leads alive:** say in one line who leads what, ask the person only "What's mine?", then run `colony claim <stream> <folder> ...` for their answer, avoiding the folders the live leads hold. Then carry on as above.
- **Orchestrator mode**, when `team.shape` is orchestrator: `colony` claims no folders and never asks "What's mine?". It names this session `<person>-orchestrator`, or resumes a stopped one of that name. Only when the person already has an orchestrator alive does it say to ask which area this session runs, such as engine or marketing: then run `colony orchestrator <area>`, which names it `<person>-<area>-orchestrator` over no folders, or resumes a stopped one of that name. Then carry on as above, under the playbook's Orchestrator section.
- **The first message is `join` or `join <lead>`:** run `colony join [<lead>]` instead, and be that lead's helper: load the `colony-builder` skill, and never ask the person anything.
- **The first message is `orchestrator` or `orchestrator <area>`:** run `colony orchestrator [<area>]` instead, and be that orchestrator for this session, whatever the mode: `<person>-orchestrator` with no area, `<person>-<area>-orchestrator` with one.
- **The first message is `o`:** it is short for `orchestrator`: run `colony o`, which does what `colony orchestrator` does with no area, and be the person's plain orchestrator, `<person>-orchestrator`, opened or resumed.

A session `colony` opened has `COLONY_SESSION` set, and keeps its role for good.
