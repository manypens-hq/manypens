# Dependencies and licenses

This file is generated: `uv run python scripts/dependencies.py` writes it from `uv.lock`,
`web/package-lock.json`, the metadata of the installed packages, and the data
files next to the script. `scripts/check_licenses.py` (the section `licenses`
of `scripts/test.sh` and the job "Licenses" of the continuous integration)
fails when a license is not on the list below, when a package with compiled
parts has no assessment, or when this file is not current. Do not edit it by
hand.

ManyPens is licensed under `AGPL-3.0-or-later`. This file records which
third-party software it builds on, under which licenses, and why these
licenses fit together with the license of ManyPens. It is a record of what was
checked and of the reasoning, written with care; it is not legal advice. The
license texts are in the third-party notices of each package:
[`manypens-core`](../packages/core/THIRD_PARTY_NOTICES.md),
[`manypens-draw`](../packages/draw/THIRD_PARTY_NOTICES.md), and
[`manypens-projects`](../packages/projects/THIRD_PARTY_NOTICES.md).

What is distributed and what is not: ManyPens comes as packages (wheel and
source distribution each): `manypens-core`, the platform, contains its code
and the shell of the web interface with the browser packages it bundles;
`manypens-draw`, the whiteboard, contains its code, the bundle of its
interface with the browser packages in it, and the fonts;
`manypens-projects`, the tool for projects, missions, and tasks, contains its
code and the bundle of its interface, which bundles no browser packages; the
suite `manypens` contains no files and installs all three. The tables below say which
package carries or installs what. A part of the code of Draw was ported from
another project; see [Ported code](#ported-code). No package contains the
Python packages it depends on: `pip` downloads those from the package index
when ManyPens is installed, each under its own license. They are listed and
checked here all the same, because an installation runs them together.

The lists, the licenses, and the assessments below describe the versions in
the lock files: `uv.lock` for the Python packages, `web/package-lock.json` for
the browser packages. The web interface in the packages is built with exactly
the versions of `web/package-lock.json`. `pip install manypens` does not read
`uv.lock`: it resolves the requirements of the packages itself and can install
newer versions of the Python packages than the ones listed here. Only the
locked versions were checked.

## Allowed licenses

The list is the smallest one that covers the dependencies. A license comes onto it when a dependency needs it, together with the reason why it is compatible. Licenses that only occur inside wheels with compiled parts are named in the assessments further down.

**Permissive licenses** (`0BSD`, `BSD-2-Clause`, `BSD-3-Clause`, `ISC`, `MIT`, `MIT-0`, `MIT-CMU`, `PSF-2.0`, `Zlib`). They allow use, change, and distribution under other terms, as long as the copyright notice and the license text are kept (0BSD and MIT-0 do not even ask for that). None of them has a condition that the AGPL forbids to add, so code under them can be part of a work under AGPL-3.0-or-later. The Free Software Foundation lists the Expat (MIT), modified BSD, FreeBSD, ISC, zlib, and Python licenses as compatible with the GPL. MIT-CMU is the license of Pillow, an MIT variant with a clause against the use of the authors' names in advertising, as the modified BSD license has it.

**Apache License 2.0** (`Apache-2.0`). A permissive license with a patent grant and a patent termination clause. It is compatible with version 3 of the GPL and of the AGPL (not with GPL version 2 alone), which the Free Software Foundation and the Apache Software Foundation both state. Notices of a NOTICE file have to be kept.

**Mozilla Public License 2.0** (`MPL-2.0`). A copyleft per file: changes to the covered files stay under the MPL. Section 3.3 allows to combine and distribute covered code with code under the GPL and AGPL (the secondary licenses), unless a file is marked as incompatible with secondary licenses; no dependency carries that mark. Only development tools use it.

**GNU licenses** (`GPL-2.0-or-later`, `LGPL-3.0-only`). The LGPL 3.0 is the GPL 3.0 with additional permissions; a work under the AGPL may use and be combined with a library under it, and section 13 of the GPL 3.0 and of the AGPL 3.0 allows to combine works under the two licenses. The library concerned (the PostgreSQL driver psycopg) is a separate package that pip installs unchanged and that anyone can replace. Code under GPL 2.0 or later can be used under the terms of GPL 3.0; only a development tool uses it.

**Public domain dedication** (`CC0-1.0`). CC0 waives all copyright as far as the law allows and otherwise grants an unconditional license; the Free Software Foundation lists it as compatible with the GPL. It grants no patent license. Only parts of a development tool (NumPy) use it.

**Font license** (`OFL-1.1`). The SIL Open Font License covers the fonts that ManyPens ships. A font is not linked into the program: it is a separate file, distributed together with the software (which condition 2 of the license allows explicitly) and kept under the OFL with its copyright notice and license text. The license of the software does not extend to it, and the OFL does not extend to the software or to documents made with the font.

## Declared licenses

For these packages the metadata does not settle the license, or the package is not installed on the platform the check runs on. Their license is declared in `scripts/license_exceptions.json` and checked against the list like every other.

| Package | License | Reason |
|---|---|---|
| colorama | BSD-3-Clause | Only installed on Windows (by pytest), so its metadata cannot be read where the check runs. Its classifier says BSD License; the license file in the wheel of version 0.4.6 is the BSD license with three clauses. |
| httpx2-jsfetch | BSD-3-Clause | Only installed where Python runs in a browser (sys_platform emscripten, a dependency of httpx2), so its metadata cannot be read where the check runs. The metadata of the wheel of version 1.0 says License-Expression: BSD-3-Clause, and its license file is that license. |
| pywin32 | PSF-2.0 | Only installed on Windows (by the MCP SDK), so its metadata cannot be read where the check runs. The metadata of the wheel of version 312 names the Python Software Foundation License (License: PSF and the classifier); the license files in the wheel are permissive as well (BSD-3-Clause style, PSF, MIT, Scintilla), see scripts/binary_packages.toml. |
| resvg-py | MIT | The metadata of the package names no license. The license file in the wheel of version 0.5.0 is the MIT license (Copyright 2024 baseplate-admin), and so is the license of the project's repository. |
| text-unidecode | GPL-2.0-or-later | The classifiers name the Artistic License and the GPL without saying which applies. The license file of version 1.3 offers a choice: GPL version 2 or later, or the Artistic License. The GPL is the choice taken here. A dependency of the browser test plugin (python-slugify), used for development only. |
| uharfbuzz | Apache-2.0 | The metadata names the license in words (License: Apache License 2.0), not as an SPDX expression. The license file in the wheel of version 0.57.0 is the Apache License 2.0, and so is the license of the project's repository. The HarfBuzz library compiled into it is under its own MIT-style license (scripts/binary_packages.toml). |
| uvloop | MIT OR Apache-2.0 | The metadata has two license classifiers (MIT and Apache) and does not say whether both apply or one can be chosen. The project states a dual license, MIT or Apache-2.0 at the user's choice, and the wheel carries both texts (LICENSE-MIT, LICENSE-APACHE). |

## Python packages installed with ManyPens (50)

What `pip install manypens` installs, on any platform and Python version, in the versions of `uv.lock`; pip resolves the requirements itself and can install newer ones. A condition says where a package is installed if not everywhere. The last column names the packages of ManyPens that require it themselves; `manypens-draw` installs `manypens-core` and with it what that one requires.

| Package | Version | License | Only if | Installed by |
|---|---|---|---|---|
| alembic | 1.20.1 | MIT |  | `manypens-core` |
| annotated-doc | 0.0.7 | MIT |  | `manypens-core` |
| annotated-types | 0.8.0 | MIT |  | `manypens-core` |
| anyio | 4.16.0 | MIT |  | `manypens-core`, `manypens-draw` |
| argon2-cffi | 25.1.0 | MIT |  | `manypens-core` |
| argon2-cffi-bindings | 26.2.0 | MIT |  | `manypens-core` |
| attrs | 26.1.0 | MIT |  | `manypens-core`, `manypens-draw` |
| cffi | 2.1.1 | MIT-0 |  | `manypens-core` |
| click | 8.5.1 | BSD-3-Clause |  | `manypens-core` |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |  | `manypens-core` |
| fastapi | 0.165.0 | MIT |  | `manypens-core` |
| h11 | 0.16.0 | MIT |  | `manypens-core` |
| httpcore2 | 2.16.2 | BSD-3-Clause | `sys_platform != 'emscripten'` | `manypens-core` |
| httptools | 0.9.0 | MIT |  | `manypens-core` |
| httpx2 | 2.16.2 | BSD-3-Clause |  | `manypens-core` |
| httpx2-jsfetch | 1.0 | BSD-3-Clause (declared) | `sys_platform == 'emscripten'` | `manypens-core` |
| idna | 3.20 | BSD-3-Clause |  | `manypens-core`, `manypens-draw` |
| jsonschema | 4.26.0 | MIT |  | `manypens-core`, `manypens-draw` |
| jsonschema-specifications | 2025.9.1 | MIT |  | `manypens-core`, `manypens-draw` |
| mako | 1.4.3 | MIT |  | `manypens-core` |
| markupsafe | 3.0.4 | BSD-3-Clause |  | `manypens-core` |
| mcp | 2.3.0 | MIT |  | `manypens-core` |
| mcp-types | 2.3.0 | MIT |  | `manypens-core` |
| opentelemetry-api | 1.45.2 | Apache-2.0 |  | `manypens-core` |
| pillow | 13.0.0 | MIT-CMU |  | `manypens-draw` |
| pycparser | 3.12 | BSD-3-Clause | `implementation_name != 'PyPy'` | `manypens-core` |
| pycrdt | 0.14.13 | MIT |  | `manypens-draw` |
| pydantic | 2.14.4 | MIT |  | `manypens-core` |
| pydantic-core | 2.50.5 | MIT |  | `manypens-core` |
| pydantic-settings | 2.16.3 | MIT |  | `manypens-core` |
| pyjwt | 2.15.1 | MIT |  | `manypens-core` |
| python-dotenv | 1.2.4 | BSD-3-Clause |  | `manypens-core` |
| python-multipart | 0.0.34 | Apache-2.0 |  | `manypens-core` |
| pywin32 | 312 | PSF-2.0 (declared) | `sys_platform == 'win32'` | `manypens-core` |
| pyyaml | 6.0.4 | MIT |  | `manypens-core` |
| referencing | 0.37.0 | MIT |  | `manypens-core`, `manypens-draw` |
| resvg-py | 0.5.0 | MIT (declared) |  | `manypens-draw` |
| rpds-py | 2026.9.1 | MIT |  | `manypens-core`, `manypens-draw` |
| sqlalchemy | 2.1.9 | MIT |  | `manypens-core` |
| sse-starlette | 3.7.1 | BSD-3-Clause |  | `manypens-core` |
| starlette | 1.10.0 | BSD-3-Clause |  | `manypens-core` |
| truststore | 0.10.5 | MIT |  | `manypens-core` |
| typing-extensions | 4.16.0 | PSF-2.0 |  | `manypens-core`, `manypens-draw` |
| typing-inspection | 0.4.5 | MIT |  | `manypens-core` |
| tzdata | 2026.6 | Apache-2.0 |  | `manypens-core`, `manypens-projects` |
| uharfbuzz | 0.57.0 | Apache-2.0 (declared) |  | `manypens-draw` |
| uvicorn | 0.54.0 | BSD-3-Clause |  | `manypens-core` |
| uvloop | 0.23.0 | MIT OR Apache-2.0 (declared) | `platform_python_implementation != 'PyPy' and sys_platform != 'cygwin' and sys_platform != 'win32'` | `manypens-core` |
| watchfiles | 1.3.0 | MIT |  | `manypens-core` |
| websockets | 17.4 | BSD-3-Clause |  | `manypens-core` |

## Python packages of the extra `postgres` (2)

What `pip install "manypens[postgres]"` (or `"manypens-core[postgres]"`) installs in addition.

| Package | Version | License | Only if | Installed by |
|---|---|---|---|---|
| psycopg | 3.3.9 | LGPL-3.0-only |  | `manypens-core` |
| psycopg-binary | 3.3.9 | LGPL-3.0-only | `implementation_name != 'pypy'` | `manypens-core` |

## Browser packages in the bundled web interface (14)

The production dependencies of `web/package.json` with everything they need. The build bundles them into the parts of the web interface: the shell, which the wheel of `manypens-core` carries (`manypens/static`), and the bundle of Draw, which the wheel of `manypens-draw` carries (`manypens/draw/static`). A part bundles what its sources import; the bundle of Draw takes the packages the shell provides (React, Yjs, and their protocols) from the shell. The last column names the packages whose part bundles it. The build minifies the bundles and keeps no license comments, so the license texts of these packages travel in the file `THIRD_PARTY_NOTICES.md` of each package, which its wheel and its source distribution carry as a license file.

| Package | Version | License | Bundled in |
|---|---|---|---|
| hachure-fill | 0.5.2 | MIT | `manypens-core`, `manypens-draw` |
| isomorphic.js | 0.2.5 | MIT | `manypens-core` |
| lib0 | 0.2.120 | MIT | `manypens-core` |
| path-data-parser | 0.1.0 | MIT | `manypens-core`, `manypens-draw` |
| perfect-freehand | 1.2.3 | MIT | `manypens-core`, `manypens-draw` |
| points-on-curve | 0.2.0 | MIT | `manypens-core`, `manypens-draw` |
| points-on-path | 0.2.1 | MIT | `manypens-core`, `manypens-draw` |
| react | 19.3.1 | MIT | `manypens-core` |
| react-dom | 19.3.1 | MIT | `manypens-core` |
| roughjs | 4.6.6 | MIT | `manypens-core`, `manypens-draw` |
| scheduler | 0.28.0 | MIT | `manypens-core` |
| y-protocols | 1.0.7 | MIT | `manypens-core` |
| y-websocket | 3.1.0 | MIT | `manypens-draw` |
| yjs | 13.6.33 | MIT | `manypens-core` |

## Fonts

The fonts are in `assets/fonts`; the wheel of `manypens-draw` carries them, with their license texts, as `manypens/draw/fonts`, and the shell of the web interface, in the wheel of `manypens-core`, carries the first 3 in its bundle. All are under the SIL Open Font License 1.1 (`OFL-1.1`). None of the license texts declares a Reserved Font Name.

| Font | Copyright | File | License text | Use |
|---|---|---|---|---|
| Kalam Regular 2.001 | Copyright (c) 2014, Indian Type Foundry | `assets/fonts/Kalam-Regular.ttf` | `assets/fonts/OFL.txt` | the handwriting font of Draw, in the web interface and in rendered PNG images |
| Schibsted Grotesk 1.100 | Copyright 2023 The Schibsted-Grotesk Project Authors | `assets/fonts/SchibstedGrotesk-Variable.ttf` | `assets/fonts/OFL-SchibstedGrotesk.txt` | the font of the web interface |
| Geist Mono 1.900 | Copyright (c) 2023 Vercel, in collaboration with basement.studio; the font file itself says: Copyright 2024 The Geist Project Authors | `assets/fonts/GeistMono-Variable.ttf` | `assets/fonts/OFL-GeistMono.txt` | the monospace font of the web interface (identifiers, key prefixes, times, and counts) |
| Noto Sans Regular 2.015 | Copyright 2022 The Noto Project Authors | `assets/fonts/fallback/NotoSans-Regular.ttf` | `assets/fonts/fallback/OFL.txt` | fallback in rendered PNG images for characters the handwriting font lacks |
| Noto Sans Symbols Regular 2.003 | Copyright 2022 The Noto Project Authors | `assets/fonts/fallback/NotoSansSymbols-Regular.ttf` | `assets/fonts/fallback/OFL.txt` | fallback in rendered PNG images (symbols) |
| Noto Sans Symbols 2 Regular 2.008 | Copyright 2022 The Noto Project Authors | `assets/fonts/fallback/NotoSansSymbols2-Regular.ttf` | `assets/fonts/fallback/OFL.txt` | fallback in rendered PNG images (symbols) |
| Noto Sans Math Regular 3.000 | Copyright 2022 The Noto Project Authors; the font file itself says: Copyright 2022 Google LLC. All Rights Reserved. | `assets/fonts/fallback/NotoSansMath-Regular.ttf` | `assets/fonts/fallback/OFL.txt` | fallback in rendered PNG images (mathematical signs) |
| Noto Color Emoji Regular 2.055 | Copyright 2022 Google Inc. | `assets/fonts/fallback/NotoColorEmoji-Regular.ttf` | `assets/fonts/fallback/OFL.txt` | fallback in rendered PNG images (emoji, in color; COLRv1, without the SVG table of the font as published) |

The logo and the icons of ManyPens (`web/public/`, `web/src/brand.css`) are part of the project, not third-party material. The [trademark notice](../TRADEMARKS.md) says how the name, the logo, and the icons may be used; the wheels and the source distributions of `manypens-core` and `manypens-draw` carry it next to the license.

## Ported code

`packages/draw/src/manypens/draw/rough.py` (`manypens/draw/rough.py` in the wheel of `manypens-draw`) draws the shapes of a rendered PNG image. It is a port to Python of the browser packages `roughjs` and `hachure-fill`, which are listed above. One part of it comes from a project that is not a package of a lock file: its sine and cosine. The server computes them as the JavaScript engine V8 does, so that a shape in a rendered PNG image has the strokes it has in the browser. They are a port to Python of code of V8 13.6 (`src/base/ieee754.cc`), which V8 adapted from fdlibm of Sun Microsystems.

- fdlibm: the notice of Sun Microsystems grants the permission to use, copy, modify, and distribute the software, provided that the notice is preserved. The file carries the notice in its header.
- The changes of V8: the license of the V8 project (its file `LICENSE.v8`) permits redistribution and use in source and binary forms, with or without modification, provided that the copyright notice, the list of conditions, and the disclaimer are kept, and that the name of Google and the names of the contributors are not used to endorse or promote a product without permission.

Both ask for nothing but to keep their notices and, in the second case, not to use the names, as the permissive licenses above do; neither has a condition that the AGPL forbids to add. Both texts are in the [notices of `manypens-draw`](../packages/draw/THIRD_PARTY_NOTICES.md), which its wheel and its source distribution carry.

## Packages with compiled parts

Wheels with compiled parts can carry third-party libraries that the license of the package does not name. For every such package of `uv.lock` the wheels were examined: the wheels for CPython 3.12 (or the wheel for the stable ABI) were downloaded from the package index, checked against the hashes of the lock file, and unpacked; looked at were the compiled files, the bundled libraries, the license files and software bills of materials (SBOM) in the wheel, and version strings in the libraries. A package that the lock file names only as a source distribution needs an assessment as well: it is built when it is installed, and that build can compile code. The wheels for the other supported Python versions of the same release come from the same build. For the packages that ManyPens installs, with the extra `postgres` as well, an assessment covers the wheels for every platform the lock file names: Linux with glibc and with musl on every processor architecture, macOS, Windows, and others where there are wheels. A wheel takes the libraries it bundles from the system it is built on, so their versions can differ between platforms; an assessment names where they do. For the packages of development and tests, which are not distributed, it covers the wheels for Linux x86-64, macOS arm64, and Windows x86-64.

Several wheels for Linux with musl bundle the runtime library of GCC, `libgcc_s` (`uharfbuzz` also `libstdc++`), because the C library musl does not provide it. It is under GPL-3.0-or-later WITH GCC-exception-3.1. The GPL version 3 and the AGPL version 3 may be combined (section 13 of each), so it is compatible. The exception covers programs compiled with GCC, not the library file itself: who redistributes such a wheel has to carry the text of the GPL and offer the source of GCC, which the wheels do not carry. ManyPens distributes no wheel of these packages, and its Docker image installs the wheels for Linux with glibc.

The assessments are kept in `scripts/binary_packages.toml`; the check fails when a package with compiled parts has none, when one of the packages below is updated without a new look at its wheels, or when the shared libraries in an installed Linux wheel differ from the ones recorded.

Supported Python versions: 3.12, 3.13, 3.14, 3.15.

### argon2-cffi-bindings 26.2.0

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: A CFFI extension module with the Argon2 reference implementation compiled in.

| Bundled | License | How |
|---|---|---|
| Argon2 reference implementation (phc-winner-argon2, commit f57e61e) | CC0-1.0 OR Apache-2.0 | compiled into the extension module |

Assessment: The reference implementation of Argon2 (with its BLAKE2 code) is offered under CC0-1.0 or Apache-2.0, at the choice of the user; both are compatible. Nothing else is bundled, on every platform.

### cffi 2.1.1

- License of the package: MIT-0
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: The extension module _cffi_backend with libffi compiled in, on Linux and Windows; on macOS it uses the libffi of the system (/usr/lib/libffi.dylib) instead.

| Bundled | License | How |
|---|---|---|
| libffi | MIT | statically linked into the extension module (Linux, Windows) |

Assessment: libffi is under the MIT license. The wheel does not carry the license text of libffi; that concerns the wheel of cffi, which ManyPens does not distribute. No shared library is bundled, on any platform.

### cryptography 50.0.2

- License of the package: Apache-2.0 OR BSD-3-Clause
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One extension module written in Rust, with OpenSSL linked in statically. The wheel carries two SBOMs: one for the Rust crates, one that names OpenSSL.

| Bundled | License | How |
|---|---|---|
| OpenSSL 4.0.3 | Apache-2.0 | statically linked |
| 39 Rust crates (pyo3, openssl, asn1, ...) | MIT OR Apache-2.0; Apache-2.0 OR BSD-3-Clause; BSD-3-Clause; MIT; Apache-2.0; Apache-2.0 WITH LLVM-exception; Unicode-3.0 (data) | compiled into the extension module, listed in the SBOM of the wheel |
| GCC runtime library libgcc_s (GCC 14.2.0) | GPL-3.0-or-later WITH GCC-exception-3.1 | shared library (Linux with musl) |

Assessment: OpenSSL 4 is under Apache-2.0 (as every OpenSSL since 3.0; the old OpenSSL/SSLeay license with its advertising clause applied up to 1.1.1 and is not involved). The Rust crates are under MIT, Apache-2.0, or BSD-3-Clause, most of them as a choice; one crate (self_cell) is offered under Apache-2.0 or GPL-2.0-only, where Apache-2.0 is the choice that fits; unicode-ident carries Unicode data under Unicode-3.0, a permissive license. All compatible. ManyPens does not use the package itself: the MCP SDK needs it (PyJWT with its extra crypto). OpenSSL and the crates are the same on every platform. The wheels for Linux with musl bundle the runtime library of GCC, libgcc_s (GCC 14.2.0), under GPL-3.0-or-later WITH GCC-exception-3.1, compatible (see the head of this file).

### httptools 0.9.0

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: Two extension modules (Cython) with the HTTP parsers llhttp and http-parser compiled in.

| Bundled | License | How |
|---|---|---|
| llhttp | MIT | compiled into the extension module |
| http-parser (the URL parser) | MIT | compiled into the extension module |

Assessment: Both parsers are under the MIT license, and the wheel carries their license texts. Compatible. The same on every platform.

### markupsafe 3.0.4

- License of the package: BSD-3-Clause
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One small extension module in C (a faster escape function), the package's own code.

Assessment: Nothing third-party is bundled. Compatible (BSD-3-Clause).

### pillow 13.0.0

- License of the package: MIT-CMU
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: Eight extension modules in C and the image libraries they use: as shared libraries next to the package on Linux (pillow.libs) and macOS (PIL/.dylibs), statically linked on Windows. The license file of the wheel carries the license texts of the bundled libraries; the wheel also has an SBOM.

| Bundled | License | How |
|---|---|---|
| libjpeg-turbo 3.2.0 | IJG AND BSD-3-Clause AND Zlib | shared library (static on Windows) |
| zlib-ng 2.3.3 | Zlib | linked into the libraries that use it (shared library on macOS) |
| libpng 1.6.58 | libpng-2.0 | shared library (static on Windows) |
| libtiff 4.7.2 | libtiff | shared library (static on Windows) |
| libwebp 1.6.0 (with libsharpyuv) | BSD-3-Clause | shared libraries (static on Windows) |
| FreeType 2.14.3 | FTL OR GPL-2.0-only | shared library (static on Windows) |
| HarfBuzz 14.5.0 | MIT-Modern-Variant | shared library (static on Windows) |
| raqm 0.11.0 | MIT | compiled into the font module |
| Little CMS 2.19.1 | MIT | shared library (static on Windows) |
| OpenJPEG 2.5.4 | BSD-2-Clause | shared library (static on Windows) |
| libavif 1.4.2 | BSD-2-Clause | shared library (static on Windows) |
| libaom (AV1 codec in libavif) | BSD-2-Clause | linked into libavif |
| dav1d (AV1 decoder in libavif) | BSD-2-Clause | linked into libavif |
| libyuv (in libavif) | BSD-3-Clause | linked into libavif |
| Brotli 1.2.0 | MIT | shared libraries (static on Windows) |
| XZ Utils (liblzma) 5.8.4 | 0BSD | shared library (static on Windows) |
| Zstandard 1.5.7 | BSD-3-Clause OR GPL-2.0-only | shared library (Linux) |
| bzip2 1.0.8 | bzip2-1.0.6 | linked into FreeType (Linux, macOS) |
| libxcb 1.17.0, libXau 1.0.9 (1.0.12 with musl) | X11 AND MIT | shared libraries (Linux, macOS) |
| libXdmcp 1.1.5 | MIT-open-group | shared library (Linux with musl) |
| libbsd 0.12.2 | BSD-3-Clause AND BSD-2-Clause AND ISC AND MIT | shared library (Linux with musl) |
| libmd 1.1.0 | BSD-3-Clause AND BSD-2-Clause AND ISC AND Beerware | shared library (Linux with musl) |
| Tcl/Tk headers | TCL | compiled against; Tcl/Tk itself is not bundled |

Assessment: Every bundled library is under a permissive license. Looked at more closely: FreeType is offered under the FreeType License (FTL) or GPL-2.0; the FTL is a BSD-style license with a credit clause that the Free Software Foundation lists as compatible with GPL version 3 (not version 2), which is what matters for AGPL-3.0. libjpeg-turbo is under the IJG license and BSD-3-Clause, with parts under zlib; the IJG license asks to state in the documentation that the software is based in part on the work of the Independent JPEG Group, which docs/dependencies.md and THIRD_PARTY_NOTICES.md of manypens-draw do by listing it. libtiff, libpng, and the X libraries are under historic permissive licenses (libtiff, libpng-2.0, X11/MIT). libaom is under BSD-2-Clause with the Alliance for Open Media Patent License 1.0, a patent grant that adds no condition on the code. Zstandard is offered under BSD-3-Clause or GPL-2.0; bzip2 is under its own BSD-style license. The SBOM of the wheel also names libimagequant (GPL-3.0-or-later) and FriBiDi (LGPL-2.1-or-later) as optional parts: neither is in the wheels. The modules contain no libimagequant code (checked in the binaries of every platform), and FriBiDi is only loaded at run time if the system has it. Both licenses would be compatible with AGPL-3.0 as well. On macOS the same libraries are bundled (zlib-ng in addition as a shared library); on Windows the same set is linked statically, without the X libraries, and the wheel for Windows on arm64 has no AVIF support (no libavif, libaom, or dav1d). The wheels for Linux with musl bundle three more libraries that libxcb needs there, all under permissive licenses: libXdmcp 1.1.5 (the X11-style license of The Open Group), libbsd 0.12.2 (BSD-3-Clause, BSD-2-Clause, ISC, MIT, and public domain; the Beerware and another BSD-style license in its sources apply only to manual pages), and libmd 1.1.0 (BSD-3-Clause, BSD-2-Clause, ISC, Beerware, and public domain; its file name says 0.1.0, the version of its interface). Their libXau is version 1.0.12 (1.0.9 with glibc). Their license texts are not in the wheel, which concerns the wheel of Pillow, which ManyPens does not distribute. Compatible.

### psycopg-binary 3.3.9

- License of the package: LGPL-3.0-only
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: Two extension modules (Cython) and the PostgreSQL client library libpq with the libraries it needs, as shared libraries next to the package: on Linux libpq, OpenSSL, MIT Kerberos, OpenLDAP, Cyrus SASL, keyutils, and libcrypt (the wheel for Linux with musl: the same without libcrypt); on macOS libpq, OpenSSL, MIT Kerberos, and OpenLDAP; on Windows libpq and OpenSSL. The wheel carries the LGPL text of psycopg, but no license texts of the bundled libraries. Unpacked were all wheels of the lock file: Linux with glibc on x86-64, ppc64le, aarch64, and riscv64, Linux with musl on x86-64, aarch64, ppc64le, and riscv64, macOS on x86-64 and arm64, and Windows x86-64.

| Bundled | License | How |
|---|---|---|
| libpq 18 (PostgreSQL client library) | PostgreSQL | shared library |
| OpenSSL 3.5.9 (Linux with glibc, macOS), 3.5.7 (Linux with musl), 3.6.5 (Windows) | Apache-2.0 | shared libraries libssl and libcrypto |
| MIT Kerberos 1.22.2, 1.21.3 with musl (libkrb5, libgssapi_krb5, libk5crypto, libkrb5support, libcom_err) | MIT | shared libraries (Linux, macOS) |
| OpenLDAP 2.6 (libldap, liblber) | OLDAP-2.8 | shared libraries (Linux, macOS) |
| Cyrus SASL 2.1.26, 2.1.27 on aarch64, 2.1.28 on riscv64 and with musl (libsasl2) | BSD-3-Clause-Attribution | shared library (Linux) |
| keyutils 1.5.8, 1.5.10 on aarch64, 1.6.3 on riscv64 and with musl (libkeyutils) | LGPL-2.1-or-later | shared library (Linux) |
| libcom_err 1.42.9 (e2fsprogs), 1.45.6 on aarch64, 1.47.2 with musl | MIT | shared library (Linux) |
| libxcrypt (libcrypt.so.1 with the interface of the libcrypt of glibc; 4.1.1 on aarch64; 4.4.36 as libcrypt.so.2 on riscv64) | LGPL-2.1-or-later | shared library (Linux with glibc) |

Assessment: psycopg and its binary part are under LGPL-3.0-only, which a work under AGPL-3.0 may use. The bundled OpenSSL is version 3.5.9 (3.5.7 in the wheel for musl, 3.6.5 on Windows), under Apache-2.0 in every examined wheel: the old OpenSSL/SSLeay license with its advertising clause, which needs an exception to be combined with the GPL, is not involved. libpq is under the PostgreSQL license (BSD style), MIT Kerberos and libcom_err under MIT-style licenses, OpenLDAP under the OpenLDAP Public License 2.8 (permissive; the Free Software Foundation lists version 2.7 as compatible with the GPL), keyutils and libcrypt under LGPL-2.1-or-later. The wheel for musl takes its libraries from Alpine Linux, in other versions (MIT Kerberos 1.21.3, Cyrus SASL 2.1.28, OpenLDAP 2.6.8, keyutils 1.6.3, libcom_err of e2fsprogs 1.47.2) under the same licenses, the same on every processor architecture. The wheels for glibc on aarch64 and riscv64 come from newer build systems and carry newer libraries under the same licenses: on aarch64 Cyrus SASL 2.1.27, keyutils 1.5.10, libcom_err 1.45.6, and libxcrypt 4.1.1 with its whole interface (on x86-64 and ppc64le only the interface of the libcrypt of glibc), on riscv64 Cyrus SASL 2.1.28, keyutils 1.6.3, and libxcrypt 4.4.36 as libcrypt.so.2. libxcrypt is under LGPL-2.1-or-later, with parts under BSD-3-Clause, BSD-2-Clause, 0BSD, and in the public domain. Cyrus SASL (Linux wheels only; in the wheels for glibc on x86-64 and ppc64le from the build system's CentOS 7 package, version 2.1.26) is under a BSD-style license with an attribution clause (BSD-3-Clause-Attribution): every redistribution has to keep the acknowledgment "This product includes software developed by Computing Services at Carnegie Mellon University". That is a notice to keep, not a restriction on use; whether it counts as a further restriction in the sense of the GPL is not settled by a statement of the Free Software Foundation. ManyPens does not distribute this wheel: pip installs it unchanged from the package index, and only for the extra postgres. Who distributes an image or a bundle that contains the wheel has to carry the notices of these libraries, because the wheel itself does not. The plain package psycopg with the libpq of the operating system is the alternative without bundled libraries. Assessed as compatible; the open point on Cyrus SASL is named here on purpose.

### pycrdt 0.14.13

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One extension module written in Rust (bindings to yrs, the Rust implementation of Yjs).

| Bundled | License | How |
|---|---|---|
| yrs 0.28.0 and 41 further Rust crates (42 on Windows) | MIT; MIT OR Apache-2.0; Unlicense OR MIT; Apache-2.0 WITH LLVM-exception; Unicode-3.0 (data) | compiled into the extension module, listed in the SBOM of the wheel |
| GCC runtime library libgcc_s (GCC 12.4.0) | GPL-3.0-or-later WITH GCC-exception-3.1 | shared library (Linux with musl) |

Assessment: All 42 crates of the SBOM in the wheel are under MIT or Apache-2.0 (most as a choice, yrs itself under MIT), one is offered under Unlicense or MIT, and unicode-ident carries Unicode data under Unicode-3.0; the wheel for Windows has one crate more, windows-link (MIT or Apache-2.0). Compatible. The wheels for Linux with musl bundle the runtime library of GCC, libgcc_s (GCC 12.4.0), under GPL-3.0-or-later WITH GCC-exception-3.1, compatible (see the head of this file).

### pydantic-core 2.50.5

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One extension module written in Rust.

| Bundled | License | How |
|---|---|---|
| 101 Rust crates (pyo3, jiter, regex, speedate, url, idna, ICU4X, ...) | MIT OR Apache-2.0; MIT; Unicode-3.0; Zlib; Unlicense OR MIT; Apache-2.0 WITH LLVM-exception; Unicode-DFS-2016 (data) | compiled into the extension module, listed in the SBOM of the wheel |
| GCC runtime library libgcc_s (GCC 12.4.0) | GPL-3.0-or-later WITH GCC-exception-3.1 | shared library (Linux with musl) |

Assessment: The crates of the SBOM in the wheel are under MIT or Apache-2.0 (most as a choice), a few offer further choices (Unlicense, BSD-2-Clause, Zlib, LGPL-2.1-or-later for a crate that is only used on UEFI targets); the ICU4X crates and their data are under Unicode-3.0, one crate carries Unicode data under Unicode-DFS-2016, both permissive licenses of the Unicode Consortium that ask to keep the notice. Compatible. The wheels for the other platforms are built with fewer crates (87 of the 101), nothing that the three do not have. The wheels for Linux with musl bundle the runtime library of GCC, libgcc_s (GCC 12.4.0), under GPL-3.0-or-later WITH GCC-exception-3.1, compatible (see the head of this file).

### pywin32 312

- License of the package: PSF-2.0 (declared)
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Windows
- Contains: Only installed on Windows (the MCP SDK needs it there). Extension modules and DLLs for the Windows API, the editor Pythonwin with the Scintilla editing component, and two executables.

| Bundled | License | How |
|---|---|---|
| Scintilla | HPND | scintilla.dll in the wheel |
| MAPI Stub Library | MIT | compiled into the MAPI module |

Assessment: The metadata names the license of the Python Software Foundation; the license texts in the wheel are BSD-3-Clause style texts of the authors, the PSF license for the parts taken from IDLE, the historic permissive license of Scintilla, and MIT for the MAPI stub library of Microsoft. All permissive and compatible. The wheel bundles no runtime library of Microsoft (no MFC or Visual C++ runtime DLL in version 312). The same in the wheels for Windows x86, x86-64, and arm64.

### pyyaml 6.0.4

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One extension module (Cython) with libyaml compiled in.

| Bundled | License | How |
|---|---|---|
| libyaml 0.2.6 | MIT | statically linked into the extension module |

Assessment: libyaml is under the MIT license. Compatible. The same on every platform.

### resvg-py 0.5.0

- License of the package: MIT (declared)
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One extension module written in Rust (bindings to resvg, which renders SVG to PNG). The metadata of the package names no license; the license file in the wheel is the MIT license.

| Bundled | License | How |
|---|---|---|
| resvg 0.48.1, usvg, tiny-skia, fontdb, harfrust and further Rust crates | MIT OR Apache-2.0; MIT; BSD-3-Clause; BSD-2-Clause; Zlib; Unlicense OR MIT; Apache-2.0 WITH LLVM-exception; Unicode-3.0 (data) | compiled into the extension module, listed in the SBOM of the wheel |
| GCC runtime library libgcc_s (GCC 12.4.0) | GPL-3.0-or-later WITH GCC-exception-3.1 | shared library (Linux with musl) |

Assessment: The crates of the SBOM in the wheel (74 on Linux; 72 on macOS and Windows, without fontconfig-parser and one of the two versions of roxmltree; so on Android) are under MIT, Apache-2.0, BSD-2-Clause, BSD-3-Clause (tiny-skia), or Zlib, most of them as a choice; unicode-ident carries Unicode data under Unicode-3.0. resvg itself is offered under Apache-2.0 or MIT. Compatible. The wheels for Linux with musl bundle the runtime library of GCC, libgcc_s (GCC 12.4.0), under GPL-3.0-or-later WITH GCC-exception-3.1, compatible (see the head of this file).

### rpds-py 2026.9.1

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One extension module written in Rust.

| Bundled | License | How |
|---|---|---|
| rpds 1.2.1 and 16 further Rust crates | MIT OR Apache-2.0; MIT; Apache-2.0 WITH LLVM-exception; Unicode-3.0 (data) | compiled into the extension module, listed in the SBOM of the wheel |
| GCC runtime library libgcc_s (GCC 12.4.0) | GPL-3.0-or-later WITH GCC-exception-3.1 | shared library (Linux with musl) |

Assessment: All 17 crates of the SBOM in the wheel are under MIT or Apache-2.0 (rpds 1.2.1 itself under MIT); unicode-ident carries Unicode data under Unicode-3.0. Compatible. The same crates on every platform. The wheels for Linux with musl bundle the runtime library of GCC, libgcc_s (GCC 12.4.0), under GPL-3.0-or-later WITH GCC-exception-3.1, compatible (see the head of this file).

### sqlalchemy 2.1.9

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: Eight extension modules (Cython), the package's own code.

Assessment: Nothing third-party is bundled. Compatible (MIT).

### uharfbuzz 0.57.0

- License of the package: Apache-2.0 (declared)
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One extension module (Cython) with HarfBuzz 15.0.0 compiled in, the text shaping engine with which the server measures text for its PNG images; and a small extension module for the package's own tests. The license file in the wheel is the Apache License 2.0 (the package's own code).

| Bundled | License | How |
|---|---|---|
| HarfBuzz 15.0.0 | MIT-Modern-Variant | statically linked into the extension module |
| GCC runtime libraries libgcc_s and libstdc++ (GCC 14.2.0) | GPL-3.0-or-later WITH GCC-exception-3.1 | shared libraries (Linux with musl) |

Assessment: HarfBuzz is under its MIT-style license (the "Old MIT" license). Built without FreeType, Graphite, ICU, or GLib. On macOS it links the system framework CoreText, on Windows the system libraries DirectWrite and Uniscribe, for shapers of the system that ManyPens does not use (it asks for HarfBuzz's own shaper). Compatible. The wheel does not carry the license text of HarfBuzz; that concerns the wheel of uharfbuzz, which ManyPens does not distribute. HarfBuzz 15.0.0 on every platform. The wheels for Linux with musl bundle the runtime libraries of GCC 14.2.0, libgcc_s and libstdc++, under GPL-3.0-or-later WITH GCC-exception-3.1, compatible (see the head of this file).

### uvloop 0.23.0

- License of the package: MIT OR Apache-2.0 (declared)
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS
- Contains: Not installed on Windows. One extension module (Cython) with libuv compiled in.

| Bundled | License | How |
|---|---|---|
| libuv 1.52.1 | MIT | statically linked into the extension module |

Assessment: libuv is under the MIT license (with small parts under BSD licenses and ISC). Compatible. The wheel does not carry the license text of libuv; that concerns the wheel of uvloop, which ManyPens does not distribute. libuv 1.52.1 on every platform.

### watchfiles 1.3.0

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One extension module written in Rust.

| Bundled | License | How |
|---|---|---|
| notify 8.0.0 and 25 further Rust crates (23 on macOS) | MIT OR Apache-2.0; MIT; ISC; CC0-1.0; Unlicense OR MIT; Apache-2.0 WITH LLVM-exception; Unicode-DFS-2016 (data) | compiled into the extension module, listed in the SBOM of the wheel |
| GCC runtime library libgcc_s (GCC 12.4.0) | GPL-3.0-or-later WITH GCC-exception-3.1 | shared library (Linux with musl) |

Assessment: The crates of the SBOM in the wheel, 26 on Linux and Windows and 24 on macOS (where fsevent-sys takes the place of inotify), are under MIT or Apache-2.0 (most as a choice), ISC (inotify), and CC0-1.0 (notify); one crate carries Unicode data under Unicode-DFS-2016. The wheels for Windows on x86 and on arm64 name the crate of their own processor (windows_i686_msvc, windows_aarch64_msvc, MIT or Apache-2.0). Compatible. The wheels for Linux with musl bundle the runtime library of GCC, libgcc_s (GCC 12.4.0), under GPL-3.0-or-later WITH GCC-exception-3.1, compatible (see the head of this file).

### websockets 17.4

- License of the package: BSD-3-Clause
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One small extension module in C (faster masking of frames), the package's own code.

Assessment: Nothing third-party is bundled. Compatible (BSD-3-Clause).

## Packages with compiled parts, development only

These packages are used to develop and test ManyPens. They are neither distributed with it nor installed by it.

### ast-serialize 0.13.1

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One extension module written in Rust (the parser of mypy).

Assessment: The 96 crates of the SBOM in the wheel are under MIT or Apache-2.0 (most as a choice), with further choices for a few (Unlicense, BSL-1.0, Zlib, BSD-2-Clause) and Unicode data under Unicode-3.0 and Unicode-DFS-2016. A development tool, not distributed.

### greenlet 3.5.6

- License of the package: MIT AND PSF-2.0
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: Extension modules in C++, the package's own code (MIT, with parts under PSF-2.0).

Assessment: Nothing third-party is bundled. Used by the browser tests (Playwright), not distributed.

### librt 0.17.0

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: Extension modules in C, the runtime library of mypyc (MIT, with parts under PSF-2.0).

Assessment: Nothing else is bundled. A development tool, not distributed.

### mypy 2.4.1

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: mypy compiled with mypyc into one extension module, and the typeshed stubs.

Assessment: mypy is under MIT, parts of the mypyc runtime under PSF-2.0, typeshed under Apache-2.0. A development tool, not distributed.

### numpy 2.5.5

- License of the package: BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: Extension modules in C and C++ and OpenBLAS as a shared library (numpy.libs), which contains the runtime library of GNU Fortran; the Windows wheel also carries the Visual C++ runtime msvcp140.dll of Microsoft.

Assessment: NumPy is under BSD-3-Clause with parts under 0BSD, MIT, Zlib, and CC0-1.0; OpenBLAS is under BSD-3-Clause; the GNU Fortran runtime is under GPL-3.0-or-later with the GCC Runtime Library Exception. The tests use NumPy to compare images. It is not distributed with ManyPens and is not installed by it.

### playwright 1.65.2

- License of the package: Apache-2.0
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), macOS, Windows
- Contains: The Playwright driver: a Node.js executable and the JavaScript package of Playwright with its third-party notices.

Assessment: Playwright is under Apache-2.0, Node.js under MIT with its bundled parts (V8, OpenSSL, ICU, and others) under permissive licenses. Used by the browser tests, not distributed.

### ruff 0.17.6

- License of the package: MIT
- In the lock file: wheels for CPython 3.12, 3.13, 3.14, 3.15; Linux (glibc), Linux (musl), macOS, Windows
- Contains: One executable written in Rust.

Assessment: Ruff is under MIT; the crates of the SBOM in the wheel are under MIT or Apache-2.0 (most), MPL-2.0 (three), Unicode-3.0, ISC, Zlib, BSD, CC0-1.0, and WTFPL (one). A development tool that is run, not linked, and not distributed.

## Python packages for development and tests only (24)

| Package | Version | License | Only if |
|---|---|---|---|
| ast-serialize | 0.13.1 | MIT |  |
| certifi | 2026.10.23 | MPL-2.0 |  |
| colorama | 0.4.6 | BSD-3-Clause (declared) | `sys_platform == 'win32'` |
| execnet | 2.1.2 | MIT |  |
| greenlet | 3.5.6 | MIT AND PSF-2.0 |  |
| httpcore | 1.0.9 | BSD-3-Clause |  |
| httpx | 0.28.1 | BSD-3-Clause |  |
| iniconfig | 2.3.1 | MIT |  |
| librt | 0.17.0 | MIT | `platform_python_implementation != 'PyPy'` |
| mypy | 2.4.1 | MIT |  |
| mypy-extensions | 1.2.0 | MIT |  |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |  |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause |  |
| pathspec | 1.1.1 | MPL-2.0 |  |
| playwright | 1.65.2 | Apache-2.0 |  |
| pluggy | 1.7.0 | MIT |  |
| pygments | 2.21.0 | BSD-2-Clause |  |
| pytest | 9.2.0 | MIT |  |
| pytest-playwright | 0.10.0 | Apache-2.0 |  |
| pytest-timeout | 2.4.0 | MIT |  |
| pytest-xdist | 3.8.0 | MIT |  |
| python-slugify | 9.2.0 | MIT |  |
| ruff | 0.17.6 | MIT |  |
| text-unidecode | 1.3 | GPL-2.0-or-later (declared) |  |

## Browser packages for development and tests only (92)

Build and test tools (Vite, Vitest, TypeScript, and what they need, including the optional packages for other platforms). None of them ends up in the bundle.

| Package | Version | License |
|---|---|---|
| @emnapi/core | 2.0.0-beta.2 | MIT |
| @emnapi/runtime | 2.0.0-beta.2 | MIT |
| @emnapi/wasi-threads | 2.2.0 | MIT |
| @jridgewell/resolve-uri | 3.1.3 | MIT |
| @jridgewell/sourcemap-codec | 1.6.0 | MIT |
| @jridgewell/trace-mapping | 0.3.31 | MIT |
| @napi-rs/wasm-runtime | 1.2.6 | MIT |
| @oxc-project/types | 0.156.0 | MIT |
| @rolldown/binding-android-arm-eabi | 1.2.19 | MIT |
| @rolldown/binding-android-arm64 | 1.2.19 | MIT |
| @rolldown/binding-darwin-arm64 | 1.2.19 | MIT |
| @rolldown/binding-darwin-x64 | 1.2.19 | MIT |
| @rolldown/binding-freebsd-x64 | 1.2.19 | MIT |
| @rolldown/binding-linux-arm-gnueabihf | 1.2.19 | MIT |
| @rolldown/binding-linux-arm64-gnu | 1.2.19 | MIT |
| @rolldown/binding-linux-arm64-musl | 1.2.19 | MIT |
| @rolldown/binding-linux-ppc64-gnu | 1.2.19 | MIT |
| @rolldown/binding-linux-s390x-gnu | 1.2.19 | MIT |
| @rolldown/binding-linux-x64-gnu | 1.2.19 | MIT |
| @rolldown/binding-linux-x64-musl | 1.2.19 | MIT |
| @rolldown/binding-openharmony-arm64 | 1.2.19 | MIT |
| @rolldown/binding-wasm32-wasi | 1.2.19 | MIT |
| @rolldown/binding-win32-arm64-msvc | 1.2.19 | MIT |
| @rolldown/binding-win32-x64-msvc | 1.2.19 | MIT |
| @rolldown/pluginutils | 1.1.1 | MIT |
| @tybys/wasm-util | 0.10.5 | MIT |
| @types/chai | 5.2.3 | MIT |
| @types/deep-eql | 4.0.2 | MIT |
| @types/estree | 1.0.10 | MIT |
| @types/react | 19.3.0 | MIT |
| @types/react-dom | 19.3.0 | MIT |
| @typescript/typescript-aix-ppc64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-darwin-arm64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-darwin-x64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-freebsd-arm64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-freebsd-x64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-linux-arm | 7.0.2 | Apache-2.0 |
| @typescript/typescript-linux-arm64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-linux-loong64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-linux-mips64el | 7.0.2 | Apache-2.0 |
| @typescript/typescript-linux-ppc64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-linux-riscv64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-linux-s390x | 7.0.2 | Apache-2.0 |
| @typescript/typescript-linux-x64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-netbsd-arm64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-netbsd-x64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-openbsd-arm64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-openbsd-x64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-sunos-x64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-win32-arm64 | 7.0.2 | Apache-2.0 |
| @typescript/typescript-win32-x64 | 7.0.2 | Apache-2.0 |
| @vitejs/plugin-react | 6.3.0 | MIT |
| @vitest/mocker | 5.1.1 | MIT |
| @vitest/spy | 5.1.1 | MIT |
| assertion-error | 2.0.1 | MIT |
| chai | 6.3.0 | MIT |
| csstype | 3.2.4 | MIT |
| detect-libc | 2.1.2 | Apache-2.0 |
| es-module-lexer | 2.3.2 | MIT |
| estree-walker | 3.0.3 | MIT |
| expect-type | 1.4.0 | Apache-2.0 |
| fdir | 6.5.0 | MIT |
| fsevents | 2.3.3 | MIT |
| lightningcss | 1.33.0 | MPL-2.0 |
| lightningcss-android-arm64 | 1.33.0 | MPL-2.0 |
| lightningcss-darwin-arm64 | 1.33.0 | MPL-2.0 |
| lightningcss-darwin-x64 | 1.33.0 | MPL-2.0 |
| lightningcss-freebsd-x64 | 1.33.0 | MPL-2.0 |
| lightningcss-linux-arm-gnueabihf | 1.33.0 | MPL-2.0 |
| lightningcss-linux-arm64-gnu | 1.33.0 | MPL-2.0 |
| lightningcss-linux-arm64-musl | 1.33.0 | MPL-2.0 |
| lightningcss-linux-x64-gnu | 1.33.0 | MPL-2.0 |
| lightningcss-linux-x64-musl | 1.33.0 | MPL-2.0 |
| lightningcss-win32-arm64-msvc | 1.33.0 | MPL-2.0 |
| lightningcss-win32-x64-msvc | 1.33.0 | MPL-2.0 |
| magic-string | 1.4.5 | MIT |
| nanoid | 3.3.20 | MIT |
| obug | 3.0.0 | MIT |
| picocolors | 1.1.1 | ISC |
| picomatch | 4.0.7 | MIT |
| postcss | 8.5.33 | MIT |
| rolldown | 1.2.19 | MIT |
| source-map-js | 1.2.4 | BSD-3-Clause |
| std-env | 4.3.0 | MIT |
| tinybench | 6.2.4 | MIT |
| tinyexec | 1.3.1 | MIT |
| tinyglobby | 0.2.17 | MIT |
| tslib | 2.9.1 | 0BSD |
| typescript | 7.0.2 | Apache-2.0 |
| vite | 8.3.8 | MIT |
| vitest | 5.1.1 | MIT |
| why-is-node-running | 3.2.1 | MIT |

## Notes on single requirements

- `opentelemetry-api>=1.44,!=1.46.0` in `packages/core/pyproject.toml`: ManyPens does not
  use the package itself, FastAPI's telemetry does. With `opentelemetry-api` 1.46.0 every
  request of a FastAPI before 0.165.2 fails with a `TypeError`; `opentelemetry-api` 1.46.1
  and FastAPI 0.165.2 both fix that, so only that one version is left out. The requirement
  has nothing to do with licenses (Apache-2.0 in every version).
- `psycopg[binary]` is only installed with the extra `postgres`. SQLite needs no driver package.
