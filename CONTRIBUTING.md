# Contributing to ManyPens

Thank you for your interest in ManyPens.

ManyPens is available under AGPL-3.0-or-later. Bug reports and feature
suggestions are welcome. We are not accepting external code, documentation or
design contributions yet. Please do not submit patches or accept the CLA. We
will publish the contribution process before opening external contributions.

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

[CLA.md](CLA.md) is the agreement that contributors will accept once external
contributions open. Until then it cannot be accepted. Under it, contributors
keep the copyright in their contributions and give the maintainer the rights
to distribute them, under the license of the project and under other terms.
Nothing in this repository asks for acceptance, and the workflow that would
record acceptances is switched off.

The confidential contact for matters of the agreement, such as a notice under
its section 5, is [cla@manypens.com](mailto:cla@manypens.com).

For a company or another legal entity, a separate process agreed with the
maintainer documents the entity, the role and power of representation of the
person who accepts for it, its GitHub accounts, and the scope of the approval.

### Template of the acceptance statement

This template is not yet in use, and nobody is asked to post it. Once external
contributions open, the request on a pull request will show the statement with
every placeholder filled in for that pull request.

```text
I accept the ManyPens CLA version [version] at [immutable commit link]
(SHA-256 [full checksum]) for my contributions in
manypens-hq/manypens#[pull request number] with base revision
[full base commit SHA] and offered revision [full head commit SHA]. I confirm
that I am authorized to grant these rights, including the additional rights
for proprietary licensing.
```
