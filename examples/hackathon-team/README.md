# Hackathon team

A team of three building one app in a weekend, each person with their own lead on their own computer.

Pick this for a hackathon or any short build where speed matters more than a review. Hack mode gates on the fast check alone, sends every line to one pinned board issue, and turns off the vault, the card board and the browser walk. `colony batch --review` adds one fresh reviewer for the last hour before the demo.

What this config sets:

- One `[accounts.<name>]` table per person. Each teammate signs in to Claude Code with their own account on their own computer, so `~/.claude` is each person's own folder.
- `merge_after_fast_check = true` lets each lead land work on `main` after a passing fast check, instead of opening a pull request.
- `[people] logins` and `names` give each post its `[Ana's Claude]` prefix and route `@ana` mentions.
- `[hack] demo` starts the countdown and the freeze, and `team_lead` names the lead that posts it.

The rest of Hack's settings come from `colony/modes/hack.toml`. Run `colony` and pick `hack`: setup asks for these values and writes the file. [docs/hackathon.md](../../docs/hackathon.md) is the one-page guide from kickoff to the demo.
