# Contributing to ManyPens

Thank you for your interest in ManyPens.

ManyPens is available under AGPL-3.0-or-later. Bug reports and feature
suggestions are welcome. We are not accepting external code, documentation or
design contributions yet. Please do not submit patches or sign the draft CLA.
We will publish the final terms and the contribution process before opening
external contributions.

## Reporting bugs and suggesting features

Bug reports and suggestions go into the
[issues](https://github.com/manypens-hq/manypens/issues). For a bug, say what
you did, what you expected, what happened instead, and which version of
ManyPens you run. Please describe a problem in words rather than attaching
code that fixes it: code from outside cannot be taken over yet.

Report vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes,
never in an issue.

## Working on the code on your own machine

The license lets you change ManyPens for yourself.
[docs/development.md](docs/development.md) describes the requirements, the
layout of the repository, and how to run single tests. In short:

```bash
scripts/dev.sh        # start database, test mailbox, and application
scripts/dev.sh stop   # stop them again
scripts/test.sh       # run every check
```

`scripts/test.sh` runs everything the continuous integration runs.

## Conventions of this repository

- Everything in this repository is written in English: identifiers, comments,
  docstrings, log and error messages, documentation, and commit messages.
  Translation files are the only exception.
- Comments explain what the code does and why. They do not reference internal
  tickets, plans, or documents that are not part of this repository.
- Every bug fix comes with a test that fails without the fix.
- New dependencies must have a license compatible with AGPL-3.0-or-later.
- Secrets are never committed. Configuration comes from a file or from
  environment variables.
- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/),
  for example `feat(cli): add init command`.
- `scripts/check_clean.py` (part of `scripts/test.sh`) fails when it finds
  German text in files, file names, commit messages, or branch names, or
  metadata embedded in images. Exceptions are listed, each with a reason, in
  `scripts/check_clean_allow.toml`.

## Contributor License Agreement

[CLA.md](CLA.md) is a draft that is not in effect and cannot be signed. It
shows the direction only: contributors would keep the copyright in their
contributions and give the maintainer the rights to distribute them, under
the license of the project and under other terms. The final text may differ.
Nothing in this repository asks for a signature, and the workflow that would
record signatures is switched off.
