"""The default language of the application is named in one place (manypens.core.texts.
DEFAULT_LANGUAGE): no other field or parameter typed `Language` in the package repeats it as a
literal, and no column `language` of the models takes a literal as its default in Python, so that
changing the default changes it everywhere. The `server_default` of a column stays a literal: the
migration that created the column fixes it."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ROOT / "packages"  # every package of the repository, with its sources in src/
HOME = ("core/texts.py", "DEFAULT_LANGUAGE")  # the one place


def typed_language(annotation: ast.expr | None) -> bool:
    return annotation is not None and any(
        isinstance(node, ast.Name) and node.id == "Language" for node in ast.walk(annotation)
    )


def literal_defaults(tree: ast.AST) -> list[tuple[int, str, str]]:
    """Fields and parameters typed `Language`, and the Python default of columns named
    `language`, whose default is a string literal: line, name, literal."""
    found = []
    for node in ast.walk(tree):
        pairs: list[tuple[ast.expr | None, ast.expr | None]] = []
        names: list[str] = []
        if isinstance(node, ast.AnnAssign):
            target = node.target.id if isinstance(node.target, ast.Name) else ""
            pairs.append((node.annotation, node.value))
            names.append(target)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            positional = [*args.posonlyargs, *args.args]
            given = positional[len(positional) - len(args.defaults) :]
            pairs += [(a.annotation, d) for a, d in zip(given, args.defaults, strict=True)]
            pairs += [
                (a.annotation, d) for a, d in zip(args.kwonlyargs, args.kw_defaults, strict=True)
            ]
            names += [a.arg for a in [*given, *args.kwonlyargs]]
        if (
            isinstance(node, ast.AnnAssign)
            and names[0] == "language"
            and isinstance(node.value, ast.Call)
        ):
            # a column: language: Mapped[str] = mapped_column(..., default=...)
            pairs += [(None, k.value) for k in node.value.keywords if k.arg == "default"]
            names += ["language.default"] * (len(pairs) - len(names))
        for (annotation, value), name in zip(pairs, names, strict=True):
            column = name == "language.default"
            if not ((column or typed_language(annotation)) and isinstance(value, ast.Constant)):
                continue
            if isinstance(value.value, str):
                found.append((value.lineno, name, value.value))
    return sorted(found)


def in_package(path: Path) -> str:
    """The path of a module of a package below its directory manypens, e.g. core/texts.py."""
    package = path.relative_to(PACKAGES).parts[0]
    return path.relative_to(PACKAGES / package / "src" / "manypens").as_posix()


def test_no_language_default_is_repeated_as_a_literal() -> None:
    found = [
        (in_package(path), name, line, value)
        for path in sorted(PACKAGES.glob("*/src/manypens/**/*.py"))
        for line, name, value in literal_defaults(ast.parse(path.read_text("utf-8")))
    ]
    assert [(f, n) for f, n, _, _ in found] == [HOME], "use DEFAULT_LANGUAGE of manypens.core.texts"


def test_the_check_finds_a_literal() -> None:
    source = (
        "class A:\n    language: Language = 'en'\n"
        "def f(x: Language = 'de', *, y: Language | None = 'en', z: Language = DEFAULT):\n"
        "    pass\n"
        "class M:\n"
        "    language: Mapped[str] = mapped_column(String(5), default='en', server_default='en')\n"
        "class N:\n"
        "    language: Mapped[str] = mapped_column(default=DEFAULT, server_default='en')\n"
        "    name: Mapped[str] = mapped_column(default='en')\n"
    )
    assert literal_defaults(ast.parse(source)) == [
        (2, "language", "en"),
        (3, "x", "de"),
        (3, "y", "en"),
        (6, "language.default", "en"),
    ]
