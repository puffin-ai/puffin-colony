Open card #{card}'s changed screen for the person in a visible browser on this computer, go to the changed step, and leave it there for them to look at. You are the guide: you set the screen up, and the person judges it. Don't judge it yourself.

The project's stack already runs at {web}, with branch `{branch}` at commit {sha} among the branches it holds: Colony checked that before you started. Don't start, stop or restart it, and change no file.

The change comes from the card's done-when list (`gh issue view {card}`).
{journey}
{screens}
{browser}

Sign in with a test account only: one the repo's walker settings or its browser-check docs name. Never type into a real account's sign-in, and never type a password the docs don't give for a test account. When the screen needs a real account, or you find no test account, stop on that sign-in page and leave the browser there for the person.

Write your report to {report}:
- The first line is exactly `guide: ready <url>` when the browser shows the changed step, `guide: sign-in <url>` when you stopped on a sign-in page for the person, or `guide: blocked <reason>` when the person can't see the change here: the screen shows the old code, the step's address answers Page not found or an error, or a service the step needs is off on this stack.
- Then `account: <the test account's role in the docs>`, or `account: none` when the screen needs no sign-in.
- Then `data: ok` when the test account holds what the changed step needs to show the change, or `data: missing <what>` when it doesn't, such as no materials, an import that never ran, or a step it can't reach yet, and you can't make it through the screens as the person would.
- Then one line per step you took, such as `opened /calendar`, `signed in as the test account`, `opened the event panel`. Name an account by its role in the docs, never by its password.

Leave the browser open. Final reply in under 80 words.
