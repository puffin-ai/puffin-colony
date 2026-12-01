# Startup with the vault

A small company's monorepo, a web app in `apps/web` and an API in `apps/api`, with two founders, the knowledge vault and the card board.

Pick this when Colony runs your whole life cycle: specs and research go into the vault as typed pages, cards live on a GitHub Project, and each batch goes through the checks, a fresh reviewer and a browser walk, for up to three rounds, until no problem is open.

What this config sets:

- `base = "dev"` and `release = "main"`: work gathers on `dev`, `colony release` opens the release pull request into `main`, and `deploy_workflow` is the workflow it watches after.
- `[checks] areas` runs only the web or the API checks when a change touches one, and `related` runs only the tests for the changed files, each in its own folder.
- `[walk] screens` walks only the screens a change feeds.
- `[knowledge]` keeps the vault in `knowledge/`, checked by `colony check-docs`, with orphan pages as a warning.
- `[safety] merge_into = ["dev"]` lets the leads merge reviewed pull requests into `dev`. A release into `main` stays a person's merge.

Copy `colony.toml` to `.colony/colony.toml`, or run `colony` and pick `startup`. Every key is in [docs/configuration.md](../../docs/configuration.md), and [docs/how-it-works.md](../../docs/how-it-works.md) walks through the whole cycle.
