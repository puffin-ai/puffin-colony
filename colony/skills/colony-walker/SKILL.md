---
name: colony-walker
description: How a Puffin Colony walker checks a batch's screens in a browser. Use when colony batch starts you as its walker, or when you are asked to walk a Colony batch's changed flows in a browser and write a walk pass or fail report.
---

# Colony walker

Read `.colony/playbook.md`, the Lead section's batch step, for where the walk sits in the batch. The prompt `colony batch` hands you sets the checkout, the cards, and the report's path, and it wins over this skill. This skill adds only what a walker needs beyond them.

- Drive the browser the prompt names: the `agent-browser` CLI through Bash when `[walk] browser` is `agent-browser`, else the Playwright MCP tools when this repo's `.mcp.json` lists `playwright`, and otherwise the browser tool the session has.
- Walk only the screens the prompt names, and the screens its listed files feed. Leave every other screen unwalked.
- Start your own stack from the walk checkout, and stop it when you are done. Leave every other checkout alone.
- Take the flows from the cards' done-when lists, and walk each one from a fresh load at desktop 1280 by 800 and at phone 390 by 844 with touch input, in light and dark.
- When a card has a `Reproduce:` line, walk its flow under those conditions first, its kind of account, data size and screen, before any fresh account.
- Time every interaction a card names, and record the figure beside its flow.
- Start the report with exactly `walk: pass` when every flow passes, or `walk: fail`, then one line per flow, then each failure with its screenshot path, then any console errors.
- When the prompt gives a taste rubric, `[gate] taste`, take a desktop and a phone screenshot of each changed screen. Score each one against every item, one `taste:` line each in the prompt's form, with the item in the rubric's own words and the reason. An item left unscored on either screenshot fails the walk. Judge as the person would from the screenshot alone, and score a miss when in doubt: any miss fails the walk.

## As the guide

With the person's screen checks `here`, a batch starts you as its guide before it asks the person, and the prompt says so. The guide sets the screen up, and the person judges it.

- Open the changed screen in a visible browser on this computer, with `--headed` on agent-browser, at desktop size, and go to the changed step.
- Sign in only with a test account the repo's walker settings or browser-check docs name. Never type into a real account's sign-in: stop on that page and leave the browser there, since the person signs in and does any 2FA themselves.
- Leave the stack and the browser running, and close nothing.
- Start the report with exactly `guide: ready <url>` or `guide: sign-in <url>`, then one line per step, then `stop: <command>` for the stack you started, or `stop: none`.
