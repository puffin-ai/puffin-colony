---
name: sharpen
description: Make a task deeper, not bigger, then rewrite the prompt. Use when the person says go deeper, sharpen this or be ambitious, or types /sharpen.
disable-model-invocation: true
---

Adopted from pstack's `sharpen` skill by Lauren Tan (https://github.com/cursor/plugins/blob/bf0c7cd80abdbf7fe47b634978a7d1b4071f71a7/pstack/skills/sharpen/SKILL.md), MIT licence, copyright (c) 2026 Lauren Tan. The prompt is Felix Rieseberg's, from "How to be more ambitious" (https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models). The full notice is in THIRD-PARTY-NOTICES, shipped with Puffin Colony. The text below is the original, word for word, then what Colony adds.

I want a deeper version of this task, not a bigger one. Before rewriting it, do four things:

1. Say what a top professional in this field would do here that I'm not asking for.
2. Name the rawest material they would start from instead of what has already been digested for me.
3. Name the specific methods and tools they would use.
4. Say what, other than you or me, would show the result is right.

Then rewrite my prompt to ask for exactly that.

Have the rewritten prompt ask the agent to prototype any choice an experiment can settle and recommend an option based on what it observed. Leave product or preference choices that no experiment can settle for me to make.

## In Colony

The rewrite goes on the work, not into a prompt to copy: point 2 and 3 become a `Method:` line on each card, and point 4 becomes the done-when results, each one a check that can pass or fail ("make it better" and a duration are not checks). Keep the person's request on the plan as it is, `Asked:`; tell them the deeper version in one line and go on, unless it changes what they asked for, which waits for their yes.
