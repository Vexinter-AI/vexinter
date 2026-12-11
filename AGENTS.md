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
  The local `.venv` MUST be kept in sync with `constraints.txt`.
  Never install dev tools unpinned. After changing `constraints.txt`,
  run `.venv/bin/pip install -e ".[dev,server]" -c constraints.txt`
  before verifying. Verify with the exact CI commands: `ruff check .`,
  `mypy vexinter services`, `pytest`.
- Release workflows (PyPI/npm) are idempotent: they skip publishing
  when the version already exists on the registry. Do not remove the
  pre-publish existence checks.

## Site mirrors

- `app/` and `components/` in this repo are stale local copies of the
  marketing site. The source of truth is `/home/facu/Proyectos/vexinter-private`
  (same relative paths). NEVER copy these files public -> private;
  edit in private and mirror private -> public only if needed.
- `docs/*.md`, `LICENSE-COMMUNITY.md`, `TERMS-OF-SERVICE.md`,
  `PRIVACY.md` are mirrored public -> private (public is source of
  truth). After editing them here, copy to the private repo and
  redeploy the site (`npm run build` + `npx wrangler pages deploy out
  --project-name vexinter` from the private repo root).
- EXCEPTION: private `docs/benchmark.md` is the site article for
  /benchmark (business narrative + links), NOT a mirror of
  `BENCHMARK.md`. `BENCHMARK.md` stays the technical benchmark and is
  only linked from the article; do not copy it over the article.
