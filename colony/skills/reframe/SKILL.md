---
name: reframe
description: Teach the expert words for what the operator is building, borrow words from neighboring fields that solved the same problem, then rewrite their description with them. Use when the person says reframe this or what is this called, or types /reframe.
disable-model-invocation: true
---

Adopted from pstack's `reframe` skill by Lauren Tan (https://github.com/cursor/plugins/blob/9e278fe4d4ecd8bfe98b1b79bf4be662efb338cc/pstack/skills/reframe/SKILL.md), MIT licence, copyright (c) 2026 Lauren Tan. The full notice is in THIRD-PARTY-NOTICES, shipped with Puffin Colony. The text below is the original, word for word, then what Colony adds.

Teach the operator the expert words for what they are building. Start from their own files, code and description, not a summary.

If their description could name more than one problem, first list the two or three problems it could be, each with the one term that names it and the sign that would tell it apart from the others. Then teach the words for the most likely one and say why you picked it.

1. Give 8 to 12 terms, ranked by how much each would change what gets built. For each, give the word and its meaning in one plain sentence, the part of their description it names, one real project, paper or system that uses it that way, with a link, and what it lets them ask an agent for.
2. Pick 2 or 3 neighboring fields that solved the same shape of problem under other names. For each, say what carries over, where the analogy breaks, and which terms come back.
3. Name what they didn't mention but should care about.
4. Rewrite their description with the new words.

Open every link and confirm it uses the term that way. Cut any citation you can't confirm. No padding.

## In Colony

The operator is the person. Their own description stays on the plan as `Asked:`; the rewritten one is your proposal, so show it to them in a few lines and use it for the plan only on their yes. When the repo has a knowledge vault with a glossary page, offer to add the terms there.
