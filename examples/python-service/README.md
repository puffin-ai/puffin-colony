# Python service

A Python API or worker with no web UI, tested with pytest against one local Postgres.

Pick this for a backend repo: there are no screens, so `walk = false`, and the reviewer's rubric drops accessibility.

What this config sets:

- `[checks] related` runs only the tests for the files a change touches, plus the guard tests in `guards`, so a one-file fix doesn't wait for the whole suite. A batch still runs `checks` in full.
- `[checks] locks` and `[locks.test-db]` make every check run take the one test database in turn, so two builders never write to it at once.
- `[services.db]` checks that Postgres is up, and `colony resume` restarts it with Docker Compose after a crash.
- `check_env_file` gives the tests their `DATABASE_URL` from a local file that git never tracks.

Copy `colony.toml` to `.colony/colony.toml`, or run `colony` and let setup write it. Every key is in [docs/configuration.md](../../docs/configuration.md), and [docs/checks.md](../../docs/checks.md) says how related checks work.
