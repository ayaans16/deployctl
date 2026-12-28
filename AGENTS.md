# deployctl

Zero-touch deployment CLI. It runs `lint -> sync -> run -> health_check -> nginx -> ssl`
against a VPS over SSH. The app on the VPS runs in Docker or in a GNU screen session.

## Layout

- `app/`: the package. `cli.py` wires the subcommands and the deploy pipeline.
- `tests/`: pytest. SSH is mocked, so no server is needed.
- `terraform/`: optional AWS EC2 provisioning.
- `Formula/`: Homebrew formula.

## Commands

```bash
pip install -e ".[dev]"
pytest tests/ -v
ruff check app/ tests/
```

## Conventions

- Keep code working on Python 3.9.
- Line length is 120.
- Read config paths inside functions, not at import time.
- A pipeline step returns a truthy value on success and a falsy one on failure.
- Ask before adding a dependency.

## Git

- Work on a branch and open a pull request. Do not push to `main` or merge.
- Commit messages are lowercase conventional commits (`feat:`, `fix:`, `docs:`, `test:`, `ci:`, `build:`, `chore:`).
- Keep commits small, with one change each.

## Safety

- Never commit `.env`, `deployctl.conf`, keys or passwords.
- Do not run commands against a real VPS, or `terraform apply`, without asking.
