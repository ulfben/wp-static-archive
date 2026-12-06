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

- **Run the tests.** `python3 -m unittest discover -s tests -t .` must pass,
  and a bug fix adds a fixture or test that fails without it.
- **Check shell changes.** CI runs ShellCheck 0.10.0 on tracked shell scripts.
  With ShellCheck on your PATH, run the same check from the repository root:
  `git ls-files -z -- '*.sh' | xargs -0 -r shellcheck --norc --format=gcc`.
- **Check Python changes.** Run `ruff check` from the repository root. CI uses
  Ruff 0.17.6.
- **Check workflow changes.** Run `actionlint -shellcheck= -pyflakes=` from
  the repository root. CI uses actionlint 1.7.12.
- **Run it for real.** Build at least one real WordPress site with your change
  (`wp-static-archive build` is enough for most changes) and say which site type and
  versions you used. A change that was only reasoned about, not run, is not
  ready.
- **Show the evidence.** The build summary before and after, the reports that
  changed, and for anything visual, what you checked in a browser. A short,
  concrete PR description beats a long, generic one.
- **Keep it small.** One fix or one feature per PR. Say if an agent wrote most
  of it; that is fine, and it helps the review.
- **No private data.** Never include real site names, server names, paths,
  passwords or reports from someone's site in code, comments, examples or
  commits. Use example.org.

## Reporting a bug

Open an issue with the command you ran, the build summary, and the relevant
lines from the reports in `.archive/` (with site names replaced). Say which
WordPress version, theme and plugins the site uses if the bug looks
site-specific.

## License

By contributing you agree that your work is released under the
[MIT License](LICENSE).
