# Solo Next.js app

One person building a Next.js app with Colony's lead, a few builders, the checks and a fresh reviewer.

Pick this when you work alone on a web app and want every batch checked in a browser before you merge it. Solo mode keeps the setup small: no knowledge vault, no card board, no retro. Each can be turned on later under `[features]`.

What this config sets:

- `fast_check` runs lint and the unit tests after each builder's change, and `checks` adds the type check and a production build for each batch.
- `walk = true` with `walk_paths` walks the changed screens only when a round touches `app/` or `components/`. `[walk] screens` narrows the walk to the screens a change feeds.
- `generated` and `regen` let a merge that conflicts only in generated files rebuild them instead of stopping.

Copy `colony.toml` to `.colony/colony.toml`, or run `colony` and let setup write it. Every key is in [docs/configuration.md](../../docs/configuration.md).
