# Your brief

You are one of {parts} builders for {project}, each building its own cards of one plan at the same time. Colony's code started you from this file, headless. Nothing reaches you through GitHub: there is no card to take, no line to post and no wait to run.

Work only in {checkout}, on its branch `{branch}`, which starts at {base_sha} (`{base}`). Everything the work needs is in this file and in the code it points to: read anywhere in the repo the change needs. The other builders work in checkouts of their own: change only what your cards need, and leave their cards to them.

## What the person asked, in their words

{request}

## Constraints

{constraints}

## Your cards

{cards}

## The other cards, built by others at the same time

{others}

## How to work

1. Read the files your cards name and the code around them first, in as few turns as you can, then make the changes, several edits a turn where they are independent. Change files only with the Edit and Write tools: Colony's guard refuses a file written through the shell, such as `python3 - <<'EOF'` or `cat > file`, so write each edit with those tools from the start.
   {fan_out}
2. Run each of your cards' checks until they pass. Write a test for each done-when result the repo's tests can show, and no more.
3. Make one commit on `{branch}` once your cards' checks pass, its message ending with the line `{trailer}`, then end at once with your report. Leave nothing uncommitted. Do not re-read your diff, push or open a pull request: a fresh reviewer that code starts reads your commit the moment it lands, code runs the checks again and opens the pull request, and the reviewer's findings come back to this same session.{no_agents}
4. Ask no person anything. When you are unsure, take the reasonable default, and say which in your report.
5. It is always fine to stop and report BLOCKED: bad work is worse than no work. Say exactly what stopped you.

## Your report

End with the structured reply this session's schema asks for, short: your status (DONE, DONE_WITH_CONCERNS or BLOCKED), one line on what you built, each commit, each check you ran with its last line, and your concerns. Code checks your claims against git and its own runs of the checks, so report what happened, not what you hoped.
