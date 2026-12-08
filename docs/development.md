# Development

How to work on ManyPens itself: the development environment, the layout of
the repository, and the tests. To write an extension, see
[Extending ManyPens](extending.md); for the conventions of the repository
and the state of external contributions, see
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Requirements

- Python 3.12 or newer and [uv](https://docs.astral.sh/uv/), which installs
  the Python dependencies from `uv.lock`.
- Node.js 22 or newer with npm, to build the web interface.
- PostgreSQL 16, either local binaries (`pg_ctl`, `initdb`) or Docker. Not
  needed if you work on SQLite only (`MP_TEST_DATABASE=sqlite`).
- [Mailpit](https://mailpit.axllent.org/) as the test mailbox: the binary
  named in `MAILPIT_BIN` or `mailpit` on the `PATH`, or Docker.
- The Playwright browsers, for the browser tests:
  `uv run playwright install chromium firefox`.
- nginx, for the browser tests through a reverse proxy.
- On macOS, FriBiDi from Homebrew (`brew install fribidi`): Pillow needs it to
  measure the width of text as the tests expect, and `scripts/dev-env.sh`
  lets Pillow find it there.

## The development environment

```bash
scripts/dev.sh          # start the database, the test mailbox, and the application
scripts/dev.sh status   # show what is running
scripts/dev.sh stop     # stop the application and the services started here
```

`scripts/dev.sh` builds the web interface, migrates the database, starts the
application with `manypens serve` on `http://127.0.0.1:8100`, and runs a
smoke test; exit code 0 means ready. Run it again after a change to restart
the application with the new code.

- Everything it creates is in `.dev/`, which is not tracked: the data
  directory `.dev/data/`, the PostgreSQL cluster, a generated secret, and the
  log of the application, `.dev/app.log`.
- The test mailbox shows every mail the application sends:
  `http://127.0.0.1:8025`.
- A service that already answers on its port is used as it is and left
  running by `stop`. Otherwise PostgreSQL and Mailpit are started with Docker
  if a daemon is reachable, or else from local binaries.
- The addresses, ports, and variables are in `scripts/dev-env.sh`; the header
  of `scripts/dev.sh` describes how the services are found.

With `MP_TEST_DATABASE=sqlite` in the environment, the application and the
tests run on SQLite, and no PostgreSQL is started:

```bash
MP_TEST_DATABASE=sqlite scripts/dev.sh
```

## The layout of the repository

| Path | Content |
|---|---|
| `src/manypens/core/` | ManyPens Core, the platform: accounts, sign-in, workspaces, access keys, the MCP endpoint, the realtime channel, mail, limits, the registry of tools and providers. |
| `src/manypens/draw/` | ManyPens Draw, the whiteboard, as a tool of the platform: boards, the board format, import and export, the MCP tools, rendering to PNG. |
| `src/manypens/extensions.py` | The public interface for extensions ([Extending ManyPens](extending.md)). |
| `src/manypens/cli.py`, `app.py`, `main.py` | The command `manypens` and the application. |
| `web/src/` | The web interface of the platform (TypeScript, React). |
| `web/draw/` | The web interface of ManyPens Draw: the board editor. |
| `schema/` | The JSON Schema of the [board format](data-format.md). |
| `tests/` | The Python tests; `tests/e2e/` holds the browser tests. |
| `scripts/` | The development environment, the test runner, and the checks. |
| `docs/` | This documentation. |

The platform does not import the whiteboard: `src/manypens/core/` knows no
tool by name, and a test keeps it that way (`tests/test_core_boundary.py`).

## Running the tests

```bash
scripts/test.sh                 # every check
scripts/test.sh lint unit       # only the named sections
scripts/test.sh unit -- -k cli  # pass arguments on to pytest
```

`scripts/test.sh` runs everything the continuous integration runs, in
sections:

| Section | What it runs |
|---|---|
| `lint` | ruff (lint and format check) and mypy |
| `unit` | the Python tests without a browser |
| `web` | the unit tests of the web interface (Vitest), the type check, a production build |
| `e2e` | the browser tests in Chromium and Firefox (Playwright) |
| `proxy` | browser tests in Chromium through nginx, configured with the example of [Running behind nginx](reverse-proxy.md) |
| `install` | the installation test: builds the wheel, [unpacks and checks it](#the-check-before-every-upload), installs it into a fresh virtual environment, starts the server from there, and checks it over HTTP and in Chromium |
| `licenses` | the license check (`scripts/check_licenses.py`): every dependency against the list of allowed licenses, and whether [Dependencies](dependencies.md) and [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) are current |
| `docs` | the checks of the documentation, see [below](#checking-the-documentation) |
| `clean` | the hygiene check, see [below](#the-hygiene-check) |

The sections `unit`, `e2e`, and `proxy` start the development environment
themselves and stop it again if they started it. A full run takes the better
part of an hour.

Variables that change a run (the header of `scripts/test.sh` lists all of
them):

| Variable | Meaning |
|---|---|
| `MP_TEST_DATABASE` | `postgresql` (the default) or `sqlite`: the database of the application and of the tests. Run both for a change that touches the database. |
| `MP_TEST_WORKERS` | The number of parallel pytest workers, 4 by default. |
| `MP_TEST_BROWSERS` | The browsers of the section `e2e`, `chromium firefox` by default. |

### Single tests

With the development environment running:

```bash
source scripts/dev-env.sh
uv run pytest tests/unit/test_health.py
uv run pytest tests/e2e/test_arrange.py -m e2e --browser chromium
(cd web && npm test)
```

### Tests with time limits

Tests that measure times (answer times, time windows, waiting times, load)
fail under the load of parallel workers. They are listed by the name of their
file in `SERIAL_MODULES` in `tests/conftest.py`; `scripts/test.sh` runs them
one by one after the parallel part. A new test with a time limit belongs in
that list.

### Checking the documentation

```bash
scripts/test.sh docs
```

The section `docs` needs neither the development environment nor a browser.
It runs:

- `scripts/check_docs.py`: every relative link in the Markdown files of the
  repository root and of `docs/` leads to an existing file, every anchor to
  an existing heading, every image exists, and every page under `docs/` is
  reachable from [the index](index.md). External links are only checked for
  their form; `scripts/check_docs.py --external` also requests each of them
  and needs network access.
- the tests with the marker `docs`, which compare the documentation with the
  code: every setting is documented and every documented setting exists,
  every MCP tool is documented, the example of the board format is valid.

The continuous integration runs this section for every change to a Markdown
file. The other sections do not run then, unless a test reads the changed
file.

### The hygiene check

```bash
uv run python scripts/check_clean.py             # the files of the repository
uv run python scripts/check_clean.py --git-log   # commit messages and names of branches and tags
uv run python scripts/check_clean.py --report    # counts per rule and path, always exit code 0
```

`scripts/check_clean.py` keeps the repository in English and free of
provenance data: it fails when it finds German text, a German file or
directory name, or metadata embedded in images and other files (text, EXIF,
and XMP data, content credentials, editor data in SVG files). Exceptions are
listed, each with its reason, in `scripts/check_clean_allow.toml`; the German
translations of the interface and of the mails are among them.

With `--git-log` the same rules run on the commit messages and on the names
of branches and tags. Lines that name people or other repositories are left
out: the trailers such as `Co-authored-by:` and `Signed-off-by:`, and the
subject of a merge. Who wrote or committed a commit is not checked, unless
`--identity` asks for it.

Every run says which rule sets it used. A project built on ManyPens can add
rules of its own without changing the script: a directory outside the
repository with a `rules.py`, named with `--rules` or in the environment
variable `CHECK_CLEAN_RULES`. Nothing is loaded from the repository itself.
The header of the script describes the interface, and
`tests/test_check_clean.py` has an example.

## Dependencies

Python dependencies are declared in `pyproject.toml` and pinned in `uv.lock`
(`uv lock` after a change); those of the web interface are in
`web/package.json` and `web/package-lock.json`. A new dependency needs a
license compatible with AGPL-3.0-or-later.

`scripts/test.sh licenses` runs `scripts/check_licenses.py`. It checks the
license of every package in `uv.lock` and `web/package-lock.json` against its
list of allowed licenses, asks for an assessment of every Python package with
a platform-specific wheel, and compares the two generated documents with what
would be written now. Where the metadata of a package does not settle its
license, declare it with a reason in `scripts/license_exceptions.json`; the
assessments are in `scripts/binary_packages.toml`.

[Dependencies](dependencies.md) and
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) are generated. Do not edit
them; after a change to the dependencies write them again, on Linux x86-64
with everything installed (`uv sync --locked --extra postgres`, and `npm ci`
in `web/`):

```bash
uv run python scripts/dependencies.py
```

## Uploading the package

### The check before every upload

Before every upload, to TestPyPI or as a release, the wheel and the source
distribution are built, unpacked, and checked. This is a fixed rule: no file
is uploaded that `scripts/check_package.py` has not passed.

```bash
uv build --wheel --out-dir dist
uv build --sdist --out-dir dist
uv run python scripts/check_package.py --require-tree dist/
```

What is uploaded is what is in the files, not what the build was meant to
put there, so the script unpacks each of them and checks the content:

- The source distribution holds exactly the files of the commit that is
  checked out, with their committed content, plus `PKG-INFO` and the built
  web interface; the wheel holds the package, the built web interface, and
  its metadata. An untracked or ignored file, or a change that is not
  committed, is a finding: build from a clean work tree, into an empty
  `dist/`.
- The built web interface holds only what its build writes: the bundles, and
  copies of the files of the commit under `web/public/`. The build copies
  that directory as it is, so a file there that Git ignores would be packed;
  the script finds it.
- Neither holds a file that never belongs into a package: a database, a
  `.env` file, a key or certificate, a `manypens.toml`, compiled Python,
  leftovers of editors, backups. The wheel holds no tests, scripts, or source
  maps.
- [The hygiene check](#the-hygiene-check) runs over the unpacked content,
  with the same rule sets as for the repository.
- The file names and the metadata carry the same version, the one of
  `pyproject.toml`.

It prints the SHA-256 of every file it checked; compare them with what the
index shows after the upload. Exit code 0 means clean, 1 findings, 2 that
nothing could be checked. The header of the script describes every check.

With `--require-tree` the script stops with exit code 2 if it cannot compare
the files with the commit, for example because Git does not answer; without
the option it would only say so and check the rest. Before an upload, always
use it. `scripts/test.sh install` runs the script on the wheel it builds
without the comparison (`--no-tree`), so that the installation test also runs
on a work tree with changes.

### Trial upload to TestPyPI

[TestPyPI](https://test.pypi.org/) is the test instance of the Python package
index. A trial upload shows how the package and its description look on an
index and lets an installation from one be tried. It is a trial only: what is
on TestPyPI is not a release. The links and the image of the description lead
to the files of the tag of the version, `v0.1.0` for version 0.1.0; they work
once that tag is public.

The workflow TestPyPI (`.github/workflows/testpypi.yml`) does all of it. A
maintainer starts it by hand, under Actions, on the branch or tag to upload.
It builds the wheel, as the installation test does, and the source
distribution, checks their names, their metadata, and that the description
renders, runs `scripts/check_package.py`, writes the SHA-256 of both files to
the log and the summary of the run, and uploads them. It never uploads to the
real index. With the input `dry_run` checked it builds and checks, and
uploads nothing.

- The upload needs the repository secret `TESTPYPI_TOKEN`, an API token of
  TestPyPI. Without it the run stops before it builds; a dry run needs no
  token.
- An index takes a file name only once. A second upload of the same version
  fails; for another trial, raise the version on a branch (for example to
  `0.1.0.dev1`) and run the workflow there.

To upload by hand instead, after the check above:

```bash
uv publish --dry-run --publish-url https://test.pypi.org/legacy/ dist/*
uv publish --publish-url https://test.pypi.org/legacy/ dist/*
```

Run the dry run first: with `--dry-run`, uv reads the files and uploads
nothing. The option needs uv 0.8.15 or newer; an older uv stops with
`unexpected argument '--dry-run'`. From uv 0.13.2 on, the dry run asks for
nothing. Older versions ask for the user name and the password here as well
and send neither: press Enter at both questions.

The upload then asks for the credentials. Enter `__token__` as the user name,
exactly this word, and paste the API token of TestPyPI as the password; uv
does not show it. The token is then on no command line, in no variable, and
in no shell history. Let uv ask for it: a token handed over in a variable of
the shell is sent as the variable holds it, an empty one too, and the index
answers only with 403.

Always name the upload address of a trial. Without `--publish-url`,
`uv publish` uploads to the real index: a release is uploaded with the same
two commands without that option, and with an API token of the real index.

### Installing from TestPyPI

To try an installation, take only ManyPens from TestPyPI and its dependencies
from the real index. Install it into a new virtual environment, outside the
checkout and its `.venv`, as in [Installation](installation.md#install-and-start):

```bash
version=X.Y.Z  # replace X.Y.Z with the version you uploaded, for example 0.1.0.dev1
python3 -m venv ~/manypens-trial
source ~/manypens-trial/bin/activate
pip download --no-deps --index-url https://test.pypi.org/simple/ "manypens==$version"
pip install "./manypens-$version-py3-none-any.whl"
```

Name the version: without it pip takes the newest final release, and a
pre-release only if there is nothing else.

Do not give pip both indexes for one installation. Anyone can upload a
package under any free name to TestPyPI, and pip takes the highest version of
a name from whichever index has it: a package there that carries the name of
a dependency would be installed, and its code run, instead of the real one.
