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

To work on the shell (`web/src/`) with the changes in the browser at once,
start the development server of Vite in `web/` while the application runs:

```bash
cd web && npm run dev   # http://localhost:5173
```

It serves the shell from its source and passes the API, the realtime
channel, and the bundles of the tools on to the application on
`MP_DEV_PORT` (8100 by default). The tools themselves come built from the
application, so a change in `web/draw/` needs `npm run build:test` (or
`scripts/dev.sh`) and a reload. `tests/e2e/test_dev_server.py` checks that a
board opens there.

With `MP_TEST_DATABASE=sqlite` in the environment, the application and the
tests run on SQLite, and no PostgreSQL is started:

```bash
MP_TEST_DATABASE=sqlite scripts/dev.sh
```

## The layout of the repository

| Path | Content |
|---|---|
| `packages/core/` | The package `manypens-core`: its `pyproject.toml`, the build hook, and the sources under `src/manypens/`. |
| `packages/core/src/manypens/core/` | ManyPens Core, the platform: accounts, sign-in, workspaces, access keys, the MCP endpoint, the realtime channel, mail, limits, the registry of tools and providers. |
| `packages/core/src/manypens/extensions.py` | The public interface for extensions ([Extending ManyPens](extending.md)). |
| `packages/core/src/manypens/cli.py`, `app.py`, `main.py` | The command `manypens` and the application. |
| `packages/draw/` | The package `manypens-draw`, with `src/manypens/draw/`: ManyPens Draw, the whiteboard, as a tool of the platform: boards, the board format, import and export, the MCP tools, rendering to PNG. |
| `packages/projects/` | The package `manypens-projects`, with `src/manypens/projects/`: ManyPens Projects, projects, missions, and tasks for teams of people and agents, as a tool of the platform: its pages, its MCP tools, its migrations ([ManyPens Projects](projects.md)). |
| `packages/suite/` | The package `manypens`, which holds no files: it installs `manypens-core`, `manypens-draw`, and `manypens-projects` in its own version. |
| `web/src/` | The web interface of the platform (TypeScript, React). |
| `web/draw/` | The web interface of ManyPens Draw: the board editor. |
| `web/projects/` | The web interface of ManyPens Projects. |
| `web/public/`, `web/src/brand.css` | The brand: logos, icons, the manifest of the web app, and the four brand colors. These files are the only source of the brand and are edited by hand; there is no generator, so when the brand changes, the PNG and ICO icons are exported again from the marks by hand. A test checks that the SVG logos, the SVG favicon, the manifest, and the theme color of `web/index.html` use exactly the brand colors (`web/src/brand.test.ts`). |
| `schema/` | The JSON Schema of the [board format](data-format.md). |
| `tests/` | The Python tests; `tests/e2e/` holds the browser tests, `tests/projects/` the tests of ManyPens Projects (Python and browser). |
| `scripts/` | The development environment, the test runner, and the checks. |
| `docs/` | This documentation. |

The packages share the package `manypens`: `manypens/__init__.py` of
`manypens-core` extends its path (`pkgutil.extend_path`), so `manypens.draw`
is found in the directory of `manypens-draw`, and `manypens.projects` in the
one of `manypens-projects`. The repository is a uv workspace of the four
packages (`pyproject.toml` at the top, never built itself);
`uv sync` installs all of them in editable form.

The platform does not import the whiteboard: `packages/core/src/manypens/core/`
knows no tool by name, and a test keeps it that way
(`tests/test_core_boundary.py`). Each package declares what its modules
import, and nothing more; `tests/test_package_dependencies.py` checks the
imports of each package against its dependencies.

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
| `install` | the installation test: builds the wheels, [unpacks and checks them](#the-check-before-every-upload), installs the packages of `MP_TEST_INSTALL_PACKAGES` (`suite`, the default, `core+draw`, `core+projects`, or `core`) into a fresh virtual environment, starts the server from there, and checks it over HTTP and, with Draw, in Chromium; it ends with a failure after 9 minutes in all (`--time-limit` of `scripts/install_test.py`) |
| `licenses` | the license check (`scripts/check_licenses.py`): every dependency against the list of allowed licenses, and whether [Dependencies](dependencies.md) and the `THIRD_PARTY_NOTICES.md` of [`manypens-core`](../packages/core/THIRD_PARTY_NOTICES.md), [`manypens-draw`](../packages/draw/THIRD_PARTY_NOTICES.md), and [`manypens-projects`](../packages/projects/THIRD_PARTY_NOTICES.md) are current |
| `docs` | the checks of the documentation, see [below](#checking-the-documentation) |
| `clean` | the hygiene check, see [below](#the-hygiene-check) |

The sections `unit`, `e2e`, and `proxy` start the development environment
themselves and stop it again if they started it. A full run takes the better
part of an hour. A section stops at its first failing command, and the run
goes on with the next section: the end of the log names every section that
failed. The sections that open a browser (`e2e`, `proxy`, `install`) first
check that the browsers of the locked Playwright version are installed and
otherwise name the command that installs them
(`scripts/check_browsers.py`).

The tests run with the Python of the development environment, the version uv
chooses; the end of the log names it. The continuous integration uses
Python 3.12, the oldest supported version. `UV_PYTHON=3.12 scripts/test.sh`
gives the same locally (uv installs Python 3.12 if it is missing); a newer
Python is fine for a local run and covers the newer version.

Variables that change a run (the header of `scripts/test.sh` lists all of
them):

| Variable | Meaning |
|---|---|
| `MP_TEST_DATABASE` | `postgresql` (the default) or `sqlite`: the database of the application and of the tests. Run both for a change that touches the database. |
| `MP_TEST_WORKERS` | The number of parallel pytest workers, 4 by default. |
| `MP_TEST_BROWSERS` | The browsers of the section `e2e`, `chromium firefox` by default. |
| `MP_TEST_GROUP` | Only this group of the sections `unit` and `e2e`, counted from 1, see [below](#groups-of-the-continuous-integration). The sections `proxy` and `docs` refuse it. |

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

### Groups of the continuous integration

The continuous integration splits the Python tests and the browser tests
into groups of test modules and runs each group as a job of its own, so that
no job takes long. The groups are listed in `tests/conftest.py`:
`PYTHON_GROUPS` for the tests without a browser, `BROWSER_GROUPS` for the
tests with the marker `e2e`; a module with both kinds of tests is in both.
With `MP_TEST_GROUP` set, a run takes only the tests of that group and
deselects the others, as one job of the continuous integration does:

```bash
MP_TEST_WORKERS=2 MP_TEST_GROUP=3 scripts/test.sh unit
```

A new test module belongs in one group of each table it has tests for, the
one that is the shortest now; the comment above the tables says how they are
balanced. `tests/test_ci_workflow.py` fails until the module is listed, and a
run with `MP_TEST_GROUP` stops when it collects a test whose module is in no
group.

The jobs with browsers download the packages of Ubuntu that the browsers need
before they install them (`scripts/apt-browser-packages.sh`): a mirror that is
too slow is left after a minute for the next one, so it does not use up the
time limit of the job.

### The pictures of the README

The picture of a board at the top of the README,
`docs/images/manypens-draw-board.png`, is made by the browser test
`tests/e2e/test_readme_image.py`: the agent "Planner" draws a flow chart on
the board "Order flow" over MCP, a person adds a note, a circle with the pen,
and an arrow in the browser, and Chromium takes the window of 1280 × 720 in
the light theme at a device scale factor of 2, saved as a PNG with a palette.
After a change to the look of a board, make it again with:

```bash
MP_WRITE_README_IMAGE=1 MP_TEST_BROWSERS=chromium scripts/test.sh e2e -- tests/e2e/test_readme_image.py
```

Without `MP_WRITE_README_IMAGE` the test makes the picture in a temporary
directory and checks that the one in the repository has the same size and
stays small. It does not compare pixels: they depend on the fonts and the
browser of the system, and the colours of the agent and of the workspace on
their IDs, which are new in every run.

The picture of ManyPens Projects in the README,
`docs/images/manypens-projects-board.png`, is made the same way by
`tests/projects/test_readme_image_browser.py`: the agent "Builder" works in
the mission "Launch the new website" of the project "Website", with a task in
progress, one with a question, and one reported done, and Chromium takes the
board view of the project in the same window. Make it again with:

```bash
MP_WRITE_README_IMAGE=1 MP_TEST_BROWSERS=chromium scripts/test.sh e2e -- tests/projects/test_readme_image_browser.py
```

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
file, together with [the hygiene check](#the-hygiene-check)
(`scripts/test.sh docs clean`). The other sections do not run then, unless a
test reads the changed file.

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

Python dependencies are declared in the `pyproject.toml` of the package that
imports them (`packages/core/` or `packages/draw/`) and pinned in `uv.lock`
for the whole workspace (`uv lock` after a change); those of the web interface are in
`web/package.json` and `web/package-lock.json`. A new dependency needs a
license compatible with AGPL-3.0-or-later.

`scripts/test.sh licenses` runs `scripts/check_licenses.py`. It checks the
license of every package in `uv.lock` and `web/package-lock.json` against its
list of allowed licenses, asks for an assessment of every Python package with
a platform-specific wheel or with no wheel at all (only a source distribution,
whose build can compile code), and compares the two generated documents with
what would be written now. Where the metadata of a package does not settle its
license, declare it with a reason in `scripts/license_exceptions.json`; the
assessments are in `scripts/binary_packages.toml`.

[Dependencies](dependencies.md) and the `THIRD_PARTY_NOTICES.md` of
[`manypens-core`](../packages/core/THIRD_PARTY_NOTICES.md),
[`manypens-draw`](../packages/draw/THIRD_PARTY_NOTICES.md), and
[`manypens-projects`](../packages/projects/THIRD_PARTY_NOTICES.md) are generated: each
package carries the notices of what it bundles and depends on. Do not edit
them; after a change to the dependencies write them again, on Linux x86-64
with everything installed (`uv sync --locked --extra postgres`, and `npm ci`
in `web/`):

```bash
uv run python scripts/dependencies.py
```

### Known vulnerabilities

The workflow Audit (`.github/workflows/audit.yml`) looks up the locked
dependencies in the databases of known vulnerabilities: `uv audit` checks
every package in `uv.lock` (all dependency groups and the extra `postgres`),
`npm audit` every package in `web/package-lock.json`, the development
packages included. Neither installs anything. It runs when a pull request or
a push to `main` changes a `pyproject.toml` (at the top or of a package),
`uv.lock`, `web/package.json`, `web/package-lock.json`, or the workflow, every Monday morning (UTC), and by
hand. Every finding fails it, also one for which no fixed version exists yet.
Before a release, its last run on `main` has to be green; start it by hand if
the last one is older than the last change to the dependencies.

In a public repository, GitHub disables a workflow with a schedule after 60
days without activity in the repository: Audit and Image cleanup then run on
no event at all, not even by hand, until the workflow is enabled again on
its page in the Actions tab (Enable workflow). Before a release, a last run
of Audit that is more than a week old is the sign.

The same checks run locally; `uv audit` is still experimental in uv, and the
option turns off the warning that says so:

```bash
uv audit --locked --preview-features audit-command --ignore GHSA-rr9w-vmjp-9cg9
(cd web && npm audit --include=dev)
```

The workflow pins the version of uv, so that a new uv cannot change what the
check does; raising it is a change of its own. A finding that is accepted on
purpose is left out by its ID on the command in the workflow, with a comment
that says why, for example
`uv audit --locked --preview-features audit-command --ignore GHSA-xxxx-xxxx-xxxx`.
`npm audit` has no such option: update the package, or the package that
pulls it in.

## Uploading the packages

ManyPens is published as several packages of one version: `manypens-core`,
`manypens-draw`, `manypens-projects`, and the suite `manypens`, which installs the others in
exactly its own version (each `pyproject.toml` pins them with `==`). They are
uploaded together, by hand, by a maintainer, and only as part of
[a release](#a-release): no workflow uploads to a package index. The files
that are uploaded are the ones the workflow Packages built, checked, and
attested for the tag: a wheel and a source distribution of each package.

### The check before every upload

Before every upload the wheels and the source distributions are unpacked and
checked. This is a fixed rule: no file is uploaded that
`scripts/check_package.py` has not passed. For a release, the files of its
GitHub release are checked as described under [A release](#a-release). Files
of your own are built into an empty `dist/` and checked like this:

```bash
uv build --all-packages --wheel --out-dir dist
uv build --all-packages --sdist --out-dir dist
uv run python scripts/check_package.py --require-tree dist/
```

What is uploaded is what is in the files, not what the build was meant to
put there, so the script unpacks each of them and checks the content:

- The source distribution of a package holds exactly the files of its
  directory (`packages/<name>/`) in the commit that is checked out, with their
  committed content, plus `PKG-INFO`, the `.gitignore` of the repository
  (which the build backend adds), and what its build hook adds: the built
  part of the web interface and the copies under `src/manypens/` (Draw: the
  schema and the fonts). The wheel holds the modules of the package, those
  additions, and its metadata. Each file is checked against the
  configuration of its own package. An untracked or ignored file, or a change that is not
  committed, is a finding: build from a clean work tree, into an empty
  `dist/`.
- The built web interface holds only what its build writes: the bundles,
  exactly the files the manifest of the build (`.vite/manifest.json`) lists,
  and copies of the files of the commit under `web/public/`. The build copies
  that directory as it is, so a file there that Git ignores would be packed;
  the script finds it.
- Neither holds a file that never belongs into a package: a database, a
  `.env` file, a key or certificate, a `manypens.toml`, compiled Python,
  leftovers of editors, backups. The wheel holds no tests, scripts, or source
  maps.
- [The hygiene check](#the-hygiene-check) runs over the unpacked content,
  with the same rule sets as for the repository.
- The file names and the metadata carry the same version, the one of the
  `pyproject.toml` of the packages, or the one of `--build-version`; a
  package that requires another package of ManyPens requires it in exactly
  that version.

It prints the SHA-256 of every file it checked; compare them with what the
index shows after the upload. Exit code 0 means clean, 1 findings, 2 that
nothing could be checked. The header of the script describes every check.

With `--require-tree` the script stops with exit code 2 if it cannot compare
the files with the commit, for example because Git does not answer; without
the option it would only say so and check the rest. Before an upload, always
use it. `scripts/test.sh install` runs the script on the wheels it builds
without the comparison (`--no-tree`), so that the installation test also runs
on a work tree with changes.

### Uploading by hand

`uv publish` uploads, and asks for the credentials itself. An upload
needs uv 0.13.2 or newer: its dry run (`--dry-run`) asks for nothing, and an
older uv either has no dry run or asks there as well. The commands of an
upload check the version first, in the same command as the dry run and the
upload; with an older uv, or none, they upload nothing and say how to update
it.

Run the dry run first: with `--dry-run`, uv reads the files and uploads
nothing. The upload then asks for the credentials. Enter `__token__` as the
user name, exactly this word, and paste the API token of the index as the
password; uv does not show it. The token is then on no command line, in no
variable, and in no shell history. This works the same in bash and in zsh,
also in the Terminal of macOS.

Let uv ask for it: a token handed over in a variable of the shell is sent as
the variable holds it, an empty one too, and the index answers only with
403. A variable can also name another upload address or another index.
So the commands of an upload start with `unset`: in this shell, it
removes the variables that `uv publish` reads for the address, the index,
and the credentials, and uv asks for the token and uploads to the address
on its command line. `unset` is the same in bash and in zsh, and a
variable that is not set is no error.

Credentials stored for the upload address are not variables, and `unset`
does not remove them: a token saved with `uv auth login`, or one for the
host in `~/.netrc`. From 0.13.2 on, uv sends such a token first, without
asking, and asks only if the index refuses it. Remove them before an
upload, so that the token you paste is the one that uploads:
`uv auth logout upload.pypi.org`. If that finds no entry
(`No matching entry found`), the token may be saved under the upload
address with its path: then run
`uv auth logout https://upload.pypi.org/legacy/`. Remove the entry for
`upload.pypi.org` from `~/.netrc` by hand.

An index takes a file name only once, even after the file was deleted there:
a second upload of the same version fails.

### A trial on TestPyPI

[TestPyPI](https://test.pypi.org/) is the test instance of the Python package
index. A trial upload there is optional and by hand, with an API token of
TestPyPI: it shows how the package and its description look on an index. It
is a trial only; what is on TestPyPI is not a release. The links and the
image of the description lead to the files of the tag of the version; they
work once that tag is public. After [the check](#the-check-before-every-upload),
on a branch whose packages say a version that is not on TestPyPI yet
(for example `0.4.0.dev1`):

```bash
unset UV_PUBLISH_URL UV_PUBLISH_INDEX UV_PUBLISH_CHECK_URL UV_PUBLISH_TOKEN \
  UV_PUBLISH_USERNAME UV_PUBLISH_PASSWORD UV_KEYRING_PROVIDER
if uv --version | awk '{ split($2, v, "."); ok = (v[1] + 0 > 0 || v[2] + 0 > 13 ||
    (v[2] + 0 == 13 && v[3] + 0 >= 2)) } END { exit ok ? 0 : 1 }'; then
  uv publish --dry-run --publish-url https://test.pypi.org/legacy/ dist/* &&
    uv publish --publish-url https://test.pypi.org/legacy/ dist/*
else
  echo "Nothing was uploaded: this needs uv 0.13.2 or newer, not $(uv --version 2>&1)." >&2
  echo "Update uv the way it was installed: brew upgrade uv (Homebrew)," >&2
  echo "uv self update (the installer of uv), or with the pip that installed it (-U)." >&2
fi
```

Always name the upload address, of a trial as of [a release](#a-release),
and remove the variables and check the version of uv first, as above.
Without `--publish-url`,
`uv publish` uploads to the address in a variable of the shell, if one is
set, and otherwise to the real index.

### Installing from TestPyPI

To try an installation, take only the packages of ManyPens from TestPyPI and
their dependencies from the real index. Install them into a new virtual
environment, outside the checkout and its `.venv`, as in
[Installation](installation.md#install-and-start).
Replace X.Y.Z with the version you uploaded, for example 0.4.0.dev1:

```bash
version=X.Y.Z
python3 -m venv ~/manypens-trial
source ~/manypens-trial/bin/activate
pip download --no-deps --index-url https://test.pypi.org/simple/ --dest ~/manypens-trial "manypens==$version" "manypens-core==$version" "manypens-draw==$version" "manypens-projects==$version"
pip install ~/manypens-trial/"manypens-$version-py3-none-any.whl" ~/manypens-trial/"manypens_core-$version-py3-none-any.whl" ~/manypens-trial/"manypens_draw-$version-py3-none-any.whl" ~/manypens-trial/"manypens_projects-$version-py3-none-any.whl"
```

`--dest` puts the downloaded files into the directory of the trial, not into
the current directory, which may be the checkout. pip takes the packages of
ManyPens from the files it is given, and the other dependencies from the
real index.

Name the version: without it pip takes the newest final release, and a
pre-release only if there is nothing else.

Do not give pip both indexes for one installation. Anyone can upload a
package under any free name to TestPyPI, and pip takes the highest version of
a name from whichever index has it: a package there that carries the name of
a dependency would be installed, and its code run, instead of the real one.

## Pre-releases and releases on GitHub

The workflow Packages (`.github/workflows/packages.yml`) builds the wheels
and the source distributions of all packages, and the
[Docker image](installation.md#docker), for four channels. It uploads nothing to a package index.

| Channel | Started by | Version | Image tags | GitHub release |
|---|---|---|---|---|
| pr | a push to a pull request of this repository | `X.Y.Z.devN+prP.gHASH` | `pr-P`, `pr-P-HASH` | none |
| edge | a push to `main` | `X.Y.Z.devN+gHASH` | `edge` | none |
| rc | the tag `vX.Y.ZrcN` | `X.Y.ZrcN` | `X.Y.ZrcN` | a pre-release |
| stable | the tag `vX.Y.Z` | `X.Y.Z` | `X.Y.Z-candidate`; `X.Y.Z` and `latest` when the release is published | a draft |

A pull request from a fork runs no job of the workflow. A manual run builds
and checks, and pushes nothing.

The version in `packages/*/pyproject.toml` stays the version of the next release. For pr
and edge, `scripts/build_version.py` derives a development version from it
and the history (its header explains the parts) and writes it, and the pins
between the packages, into every `pyproject.toml` of the packages in the work tree
of the run, never into a commit. A tag is
built only if it is the commit checked out and the `pyproject.toml` files
say its version (a release candidate may also have its release there). A release
candidate is built only for the newest line: once its release or a newer one
is out, its tag is refused, also for a fix of an older line (`v0.1.2rc1` next
to `v0.2.0`). To see what a build of your commit would be:

```bash
git fetch --tags
uv run --no-project python scripts/build_version.py edge
uv run --no-project python scripts/build_version.py pr 123
```

Without any release tag (a clone without its tags) the script stops instead
of deriving a version lower than the releases that are out.

Every run checks the packages as [before every upload](#the-check-before-every-upload),
with `scripts/check_package.py --require-tree --build-version VERSION`: the
option accepts the derived version and pins of the `pyproject.toml` files as the only
difference from the commit. The image of each platform is then built from
exactly these wheels on a runner of that platform, without emulation:
linux/amd64 on `ubuntu-24.04`, linux/arm64 on `ubuntu-24.04-arm` (the job
platform, once for each). There it is started and checked
(`scripts/check_image.sh`: health, the version of every package, Draw
loaded, user, clean stop), and only then
the job logs in to the registry and pushes the image by its digest, without
a tag. The push builds once more from the cache of the same builder; it has
to give the image configuration that was tested, and the pushed manifest has
to name it, or the job fails. The job publish builds nothing: it puts the two
tested images together into one index with the tags of the channel
(`docker buildx imagetools create`), checks that the index lists exactly
these two, and attests the build provenance of the index and of the files;
`gh attestation verify` checks it. The image that is published is therefore
the one that was started, on both platforms.

To build the image locally, from the work tree or from checked wheels:

```bash
docker build --tag manypens:local .
docker buildx build --build-arg WHEEL_SOURCE=dist --build-context dist=wheel/ --tag manypens:local .
```

With `WHEEL_SOURCE=dist` the build context `dist` has to hold the wheels of
all packages and their `SHA256SUMS`, nothing else; the build checks every
wheel against it.

`scripts/check_docker_move.py` runs the commands of
[Moving a pip installation to Docker](installation.md#moving-a-pip-installation-to-docker)
with such an image and the `manypens` of the development environment: a pip
installation with an account and a board with an image moves into a volume
and back, and a copy without the owner of the image is refused with a
message. It needs Docker and takes about 40 seconds once the image is built;
run it after a change to the guide, the image, or `docker/entrypoint.sh`. A
manual run of the workflow CI runs it as well, with an image built from the
same commit (job "Move to Docker (image)"):

```bash
uv run python scripts/check_docker_move.py manypens:local
```

`tests/test_docker_move_guide.py` makes sure, without Docker, that the check
still runs every step of the guide as it is written.

`scripts/upgrade_test.py` runs the commands of
[From 0.3 to 0.4](installation.md#from-03-to-04): it installs `manypens==0.3.0`
from the package index into fresh virtual environments and updates them to
the wheels of the work tree with pip as the guide says, with `uv pip`, and with
pip's `--upgrade` followed by the repair of the guide, with `uv tool`, and
with pipx; and it removes the suite alone from an installation and brings
the command back as the guide says. It needs the package index and takes a
few minutes; the job "Update from 0.3" of the workflow CI
runs it in every run:

```bash
uv run python scripts/upgrade_test.py
```

The workflow Image cleanup (`.github/workflows/images-cleanup.yml`) deletes
the images of closed pull requests (`pr-P` and every `pr-P-HASH`), when a pull
request is closed and once a week; a manual run with `dry_run` only lists
them. It also deletes the image of a platform that no index lists and that
was pushed more than 7 days ago: what a run left behind when it failed or
was cancelled between the push of a platform and the index. An index is
deleted before the images of its platforms: when the registry refuses to
delete an index, it stays with every image it lists, and the run fails and
names it, to be deleted by hand in the settings of the package; an image of
a platform that could not be deleted after its index is taken by the rule
for images without an index. Images of releases, their candidates, release
candidates, `edge`, and earlier images of `edge` (an index without a tag)
are never deleted.

### A release

A release candidate and the release go the same way: tag, check the files
the workflow built, upload exactly these files by hand. The upload of a
release candidate to the package index is the rehearsal of the upload of the
release.

1. On `main`, the `pyproject.toml` of every package says the version (and
   pins the other packages to it; `scripts/build_version.py` checks that),
   `CHANGELOG.md` has its section, and the last run of the workflow Audit is green
   ([Known vulnerabilities](#known-vulnerabilities)).
2. For a release candidate, push the tag `vX.Y.ZrcN`. The workflow publishes
   the image `X.Y.ZrcN` and a pre-release on GitHub with the wheels, the
   source distributions, and `SHA256SUMS`. A pre-release is published at
   once, not as a draft: anyone can download its files before the upload,
   and GitHub never marks it as the latest release. Upload its files as in
   step 4. On the package index, pip takes a release candidate only when it
   is named with its version (`manypens==X.Y.ZrcN`) or with the option
   `--pre`; an installation without either stays on the newest release.
3. For the release, push the tag `vX.Y.Z`. The workflow builds and checks as
   for every channel, pushes the image as `X.Y.Z-candidate` only, and creates
   a draft release with these files. No image tag `X.Y.Z` or `latest`
   exists yet.
4. Upload the files of the GitHub release (the pre-release, or the draft of
   the release) to the package index, by hand. This is the usual way: the
   files the workflow built, checked, and attested are the ones on the
   package index and on the release, and the text of the release stays
   true. In a clean checkout of the tag (`git status` shows nothing),
   download them, check them against `SHA256SUMS`, verify the attestation of
   each, and run the check before every upload over exactly these files.
   A draft is visible only to those who may write to the repository: `gh`
   has to be logged in (`gh auth login`) with such an account.

   In the first line, put the version of the tag without the `v`: `X.Y.Z`
   for the release, `X.Y.ZrcN` for a release candidate. The commands run in
   bash and in zsh (the shell of macOS); paste them as they are, without
   comments of your own, since an interactive zsh does not take `#` as the
   start of a comment.

   ```bash
   version=X.Y.Z
   git checkout "v$version"
   release="$HOME/release-$version"
   mkdir "$release"
   gh release download "v$version" --repo manypens-hq/manypens --dir "$release"
   (cd "$release" && shasum -a 256 --check --strict SHA256SUMS)
   files=()
   for package in manypens_core manypens_draw manypens_projects manypens; do
     files+=("$release/$package-$version-py3-none-any.whl" "$release/$package-$version.tar.gz")
   done
   for file in "${files[@]}"; do
     gh attestation verify "$file" --repo manypens-hq/manypens \
       --signer-workflow manypens-hq/manypens/.github/workflows/packages.yml \
       --source-ref "refs/tags/v$version" --source-digest "$(git rev-parse "v$version^{commit}")" \
       --deny-self-hosted-runners
   done
   uv run python scripts/check_package.py --require-tree --build-version "$version" "${files[@]}"
   ```

   `shasum` is there on macOS and on most Linux systems (it comes with
   Perl), unlike `sha256sum`, which macOS has only in newer versions and
   with options of its own. The attestation of the workflow covers the
   files of `SHA256SUMS`, one by one; `SHA256SUMS` itself stays out of the
   check of the packages, so the files are named one by one, in `files`: the
   wheel and the source distribution of each package (file names with `_`
   for `-`). The packages come in the order of the upload, the suite
   `manypens` last, so that the index never offers the suite before the
   packages it requires. Add any further checks of your own.

   `--build-version "$version"` is the option the workflow checked its
   files with: before it builds, it writes the version of the tag into the
   line `version = "..."` and the pins of the `pyproject.toml` of each
   package. For a release candidate whose packages say the version of its
   release (`X.Y.Z` at the tag `vX.Y.ZrcN`), those lines are the one
   difference between the files and the checkout, and the option accepts
   exactly them; without it the check reports `pyproject.toml` and the
   version. Where the packages say the version of the tag already, the
   option changes nothing.

   Every command has to succeed. If one fails, stop: upload nothing. Then,
   in the same shell, upload exactly these files to the upload address
   of the real index, the dry run first (see
   [Uploading by hand](#uploading-by-hand)), with an API token of the real
   index:

   ```bash
   unset UV_PUBLISH_URL UV_PUBLISH_INDEX UV_PUBLISH_CHECK_URL UV_PUBLISH_TOKEN \
     UV_PUBLISH_USERNAME UV_PUBLISH_PASSWORD UV_KEYRING_PROVIDER
   if uv --version | awk '{ split($2, v, "."); ok = (v[1] + 0 > 0 || v[2] + 0 > 13 ||
       (v[2] + 0 == 13 && v[3] + 0 >= 2)) } END { exit ok ? 0 : 1 }'; then
     uv publish --dry-run --publish-url https://upload.pypi.org/legacy/ "${files[@]}" &&
       set -- "${files[@]}" &&
       while [ $# -gt 1 ]; do
         echo "Uploading ${1##*/} and ${2##*/}"
         uv publish --publish-url https://upload.pypi.org/legacy/ "$1" "$2" || break
         shift 2
       done
   else
     echo "Nothing was uploaded: this needs uv 0.13.2 or newer, not $(uv --version 2>&1)." >&2
     echo "Update uv the way it was installed: brew upgrade uv (Homebrew)," >&2
     echo "uv self update (the installer of uv), or with the pip that installed it (-U)." >&2
   fi
   ```

   If the index answers 403 although the token is right, the markers a
   terminal puts around pasted text (bracketed paste) may have become part
   of the password. The terminal adds them while that mode is on; bash and
   zsh switch it on for their own prompt and off before they run a command,
   so they do not reach the question of uv as a rule. Where they do, type
   the token instead of pasting it. Nothing was uploaded: run the commands
   of the upload again, in the same shell.

   `uv publish` does not keep the order of the files it is given: with all
   of them in one call, the suite may come first. So the dry run checks all
   files at once, and the upload then takes them two at a time, in the order
   of `files`: the wheel and the source distribution of one package per call
   of `uv publish`, the suite last. A call starts only after the one before
   it succeeded; if one fails, the packages after it are not uploaded.

   uv asks for the credentials at each call, and the line before it names
   the files: paste a token for the whole account each time, or the token of
   the project of that package. Each package has a project of its own on
   the index. The first upload of a new package needs a token for the whole
   account: a token for one project exists only once the project does. If
   the upload stops halfway, run the commands of the upload again: the
   index answers a file it has already with success and leaves it as it is,
   as long as it is the same file.

   Then check what the index has: the wheel and the source distribution of
   every package, each package complete before the first file of the next
   one, the suite last.

   ```bash
   uv run python scripts/check_upload.py "$version"
   ```

   It lists the files with the time of their upload and ends with a line
   that says they are all there in the order of the upload; otherwise it
   names what is missing or which package came too early, and exits with 1.
   A file the index got moments ago may be missing from its answer for a
   minute: run the check again before you look further.

5. Only if the files of the draft cannot be taken: build and check your own
   on the checked-out tag, as described under
   [The check before every upload](#the-check-before-every-upload) (`dist/`
   holds the wheels and the source distributions, nothing else). Then the
   draft no longer offers what the package index will have, and its text,
   which says that the attached files were built by the workflow and how to
   verify their attestation, no longer holds. Replace its files and its
   `SHA256SUMS` with yours, and its text: with `--replaced`,
   `scripts/release_notes.py` writes the same text with a sentence saying
   that the attached files are the ones on the package index, with their
   SHA-256 sums in `SHA256SUMS`. Still on the checked-out tag:

   ```bash
   version=X.Y.Z
   own="$HOME/release-$version-own"
   mkdir "$own"
   (cd dist && shasum -a 256 -- *.whl *.tar.gz) > "$own/SHA256SUMS"
   files=()
   for package in manypens_core manypens_draw manypens_projects manypens; do
     files+=("dist/$package-$version-py3-none-any.whl" "dist/$package-$version.tar.gz")
   done
   gh release upload "v$version" --repo manypens-hq/manypens --clobber "${files[@]}" "$own/SHA256SUMS"
   python3 scripts/release_notes.py --replaced "$version" > "$own/notes.md"
   gh release edit "v$version" --repo manypens-hq/manypens --notes-file "$own/notes.md"
   ```

   Then, in the same shell, upload these files with the commands of the
   upload in step 4: `files` names them now. Check the index afterwards
   with `scripts/check_upload.py`, as there.

   The image stays the one built from the wheels of the workflow, and the
   attestation of the files covers only the files of the workflow. This
   step is for a release only: a release candidate whose files cannot be
   taken is replaced by the next release candidate, with a tag of its own.
6. Publish the draft. That starts the workflow again: the job promote checks
   that the release is published, checks the image `X.Y.Z-candidate` (both
   platforms, version and commit in its labels, the attestation of this
   workflow for the tag), and gives that same image, without a new build,
   the tag `X.Y.Z`, and `latest` if no newer release is published (the
   GitHub releases that are published and not pre-releases; a newer tag
   whose release is not published does not count). Only then the images
   `X.Y.Z` and `latest` exist. The runs of promote wait for each other in
   one queue, so that releases published at nearly the same time never
   leave `latest` on the older one. GitHub keeps only one waiting run in
   it: if a third release is published while one runs and one waits, the
   waiting run is cancelled. Run it again (Re-run jobs in the run of the
   workflow); GitHub allows that up to 30 days after the initial run. That
   is safe: promote changes nothing but the tags, checks the candidate
   again, gives the same image the same tags, and decides `latest` from the
   releases published at that moment. A re-run gets the event of the first
   run, so promote asks again whether the release is published: if it was
   turned back into a draft, marked as a pre-release, or deleted in
   between, the run fails and tags nothing.
