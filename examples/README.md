# Examples

Four small, complete setups. Each folder holds a `colony.toml` to copy to `.colony/colony.toml` and a README that says when to pick it.

| Example | Mode | For |
| --- | --- | --- |
| [solo-nextjs](solo-nextjs/) | Solo | One person, one Next.js app, with the browser walk on |
| [python-service](python-service/) | Solo | A Python API with no screens, related tests and one shared test database |
| [hackathon-team](hackathon-team/) | Hack | Three people, one weekend, a demo countdown |
| [startup-with-vault](startup-with-vault/) | Startup | A two-founder monorepo with the vault, the card board and a `dev` to `main` release |

`colony` setup writes the same file from your answers, so you rarely need to copy one. Read an example to see what a finished config looks like, or to start from one close to your repo. Every key is described in [docs/configuration.md](../docs/configuration.md), and `tests/test_examples.py` loads each file with Colony's own config reader.
