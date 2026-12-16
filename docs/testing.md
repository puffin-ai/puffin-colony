# Real-use testing

Testers and leads check work on a running app the way a person would use it. This page covers what they share: the test accounts and fixtures the person prepared.

## Test accounts and fixtures

A person often prepares test accounts and test data before testing starts, such as an admin account on staging, a shop seeded with orders, or a sandbox payment account. Colony keeps a list of them, the registry, in `.colony/fixtures.toml`. It is committed with the repo, so every tester and every lead on every computer reads the same list, and reuses what is there instead of asking the person again.

The registry holds references only: what each one is, where it lives, its login name, how to make or reset it, and where its secret is kept, such as a password manager's entry. It never holds a password, a token or any other secret: `colony fixtures add` refuses a value that looks like one.

```sh
colony fixtures add account staging-admin --what "an admin account on staging" --where staging \
  --login qa-admin@example.test --secret-at "the team vault, entry QA admin"
colony fixtures add fixture seeded-shop --what "a shop with 40 orders" --how "make seed-shop"
colony fixtures
```

- `colony fixtures` lists them, and `--json` prints them for a script. `colony fixtures remove <name>` drops one. Adding a name again replaces it.
- Commit `.colony/fixtures.toml` with your next change, so the other computers read it.
- `colony needs` refuses a question about test accounts or test data while the registry holds any, and names them, so the lead reuses one. When none fits, the lead asks again with `--new-fixture`, and says what the registry lacks.
