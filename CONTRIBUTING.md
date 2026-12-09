# Contributing

Thanks for looking. This tool was written to archive one set of old sites, and
it does that job. It is maintained, but not actively developed: bug fixes are
always welcome, and features are welcome when they come with the work done.
Issues labelled `help wanted` describe larger changes that are open for anyone
to take on.

## AI-assisted contributions are welcome

Much of this tool was written and debugged with an AI coding agent, and the
repository is set up for agents: [AGENTS.md](AGENTS.md) has the safety rules,
the layout, where each kind of fix belongs and how to test a change, and
[docs/workflow.md](docs/workflow.md) is the procedure for archiving a site.
Most agents read AGENTS.md (or CLAUDE.md) on their own.

Agent-written or not, a PR is yours: you have read the diff and you stand
behind it. In particular:

- **Run the local checks.** Use the [commands below](#local-checks). A bug fix
  adds a fixture or test that fails without it.
- **Run it for real.** Build at least one real WordPress site with your change
  (`wp-static-archive build` is enough for most changes) and say which site type and
  versions you used. A change that was only reasoned about, not run, is not
  ready.
- **Show the evidence.** The build summary before and after, the reports that
  changed, and for anything visual, what you checked in a browser. A short,
  concrete PR description beats a long, generic one.
- **Keep it small.** One fix or one feature per PR. Say if an agent wrote most
  of it; that is fine, and it helps the review.
- **Link the issue.** A PR that fixes an issue says `Closes #N` in its
  description, so the issue closes when it merges; `Part of #N` when it fixes
  only part of it.
- **No private data.** Never include real site names, server names, paths,
  passwords or reports from someone's site in code, comments, examples or
  commits. Use example.org.

## Local checks

Run this block from the repository root in Bash on Linux. Use Python 3.10 or
later and put the lint tools on your PATH. CI uses ShellCheck 0.10.0,
shfmt 3.15.0, Ruff 0.17.6, actionlint 1.7.12, and mypy 2.4.1.

```bash
(
  set -euo pipefail
  git ls-files -z -- '*.sh' | xargs -0 -r shellcheck --norc --format=gcc
  git ls-files -z -- '*.sh' | xargs -0 -r shfmt -d
  ruff check
  ruff format --check --output-format=concise
  actionlint -shellcheck= -pyflakes=
  mypy --python-version 3.10 --strict lib/common.py lib/sites.py lib/report.py
  PYTHONWARNINGS=error::DeprecationWarning,error::SyntaxWarning \
    python3 -m unittest discover -s tests -t . -v
)
```

To apply formatting, run `ruff format` for Python and
`git ls-files -z -- '*.sh' | xargs -0 -r shfmt -w` for Bash.

With Docker Compose available, run `tests/e2e/run.sh` for the end-to-end fixture
suite.

### Optional pre-commit formatting

Install [prek](https://prek.j178.dev/installation/) and run this once from the
repository root.

```sh
prek install --prepare-hooks
```

The hook formats staged Bash and Python files with the same shfmt and Ruff
versions as CI. If a formatter changes a file, review the diff, stage the
formatting, and retry the commit.

## Reporting a bug

Open an issue with the command you ran, the build summary, and the relevant
lines from the reports in `.archive/` (with site names replaced). Say which
WordPress version, theme and plugins the site uses if the bug looks
site-specific.

## License

By contributing you agree that your work is released under the
[MIT License](LICENSE).
