# Project Rules

## Git commits

- NEVER add AI attribution to commits: no "Generated with ..." lines,
  no "Co-Authored-By" trailers for Devin or any bot/agent, no mention
  of AI tools in commit messages. Commit as the repo owner only.

## Git identity

- NEVER invent or alter git author/committer name or email. Always use
  the identity already configured in the repository. If none is
  configured, ask the user, never fabricate one.

## CI parity

- CI installs with `pip install -e ".[dev,server]" -c constraints.txt`.
  The local `.venv` MUST be kept in sync with `constraints.txt` —
  never install dev tools unpinned. After changing `constraints.txt`,
  run `.venv/bin/pip install -e ".[dev,server]" -c constraints.txt`
  before verifying. Verify with the exact CI commands: `ruff check .`,
  `mypy vexinter services`, `pytest`.
- Release workflows (PyPI/npm) are idempotent: they skip publishing
  when the version already exists on the registry. Do not remove the
  pre-publish existence checks.
