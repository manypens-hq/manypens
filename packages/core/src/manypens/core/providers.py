"""The providers of an application: its authentication, image store, quota policy, and the
receivers of its events.

Each comes built in or from an installed package, through an entry point of the group
`manypens.extensions` whose name is the kind and the name of the provider:

    [project.entry-points."manypens.extensions"]
    "auth.sso" = "example.sso:SingleSignOn"
    "images.s3" = "example.storage:S3Images"

| kind     | setting  | built in   | interface (manypens.extensions) |
|----------|----------|------------|---------------------------------|
| `auth`   | `auth`   | `password` | `AuthProvider`                  |
| `images` | `images` | `files`    | `ImageStore`                    |
| `quota`  | `quota`  | `config`   | `QuotaPolicy`                   |
| `events` | `events` | (none)     | `EventSink`, a list of names    |

The settings choose them by name (manypens.toml, MP_AUTH, MP_IMAGES, MP_QUOTA, MP_EVENTS with names
separated by commas, in the order of the configuration); without a setting the built-in one is used
and no receiver of events (the admin log is always there, manypens.core.adminlog). Only the chosen
ones are loaded: the object of the entry point is called with the settings and has to return an
instance of the interface of its kind. A name that is not installed, an entry point that cannot be
loaded, and an object of the wrong kind stop the start with an ExtensionError (exit code 2), as a
built-in name that an entry point takes as well.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import metadata
from typing import TYPE_CHECKING, Any

from .events import EventSink
from .images import FileImages, ImageStore
from .quotas import ConfiguredQuotas, QuotaPolicy
from .registry import GROUP, ExtensionError
from .signin import AuthProvider, PasswordAuth

if TYPE_CHECKING:
    from .config import Settings


@dataclass(frozen=True)
class Kind:
    """A kind of provider: the prefix of its entry points, its setting, its interface, and its
    built-in providers."""

    name: str
    setting: str
    interface: type
    builtin: dict[str, Callable[[Settings], Any]]


KINDS = {
    "auth": Kind("auth", "auth", AuthProvider, {PasswordAuth.name: PasswordAuth}),
    "images": Kind("images", "images", ImageStore, {"files": FileImages}),
    "quota": Kind("quota", "quota", QuotaPolicy, {"config": ConfiguredQuotas}),
    "events": Kind("events", "events", EventSink, {}),
}


@dataclass(frozen=True)
class Providers:
    auth: AuthProvider
    images: ImageStore
    quota: QuotaPolicy
    sinks: tuple[EventSink, ...]


def _entry_points(
    kind: Kind, name: str, found: Sequence[metadata.EntryPoint]
) -> list[metadata.EntryPoint]:
    return [e for e in found if e.name == f"{kind.name}.{name}"]


def _installed(kind: Kind, found: Sequence[metadata.EntryPoint]) -> list[str]:
    names = set(kind.builtin)
    names |= {e.name.partition(".")[2] for e in found if e.name.partition(".")[0] == kind.name}
    return sorted(n for n in names if n)


def provider(
    kind: Kind, name: str, settings: Settings, found: Sequence[metadata.EntryPoint] | None = None
) -> Any:
    """The provider `name` of `kind`, made for `settings`. Raises ExtensionError if it cannot be
    used."""
    found = list(metadata.entry_points(group=GROUP) if found is None else found)
    entries = _entry_points(kind, name, found)
    where = f"The setting {kind.setting} (MP_{kind.setting.upper()} or in manypens.toml)"
    if name in kind.builtin:
        if entries:
            raise ExtensionError(
                f"The extension {entries[0].name} ({entries[0].value}) cannot take the name of the "
                f"built-in {kind.name} provider {name}"
            )
        factory: Any = kind.builtin[name]
        label = f"the built-in {kind.name} provider {name}"
    else:
        if not entries:
            raise ExtensionError(
                f"{where} names {name!r}, which is not installed (installed: "
                f"{', '.join(_installed(kind, found)) or 'none'})"
            )
        if len(entries) > 1:
            raise ExtensionError(
                f"Two extensions are named {kind.name}.{name}: "
                f"{', '.join(e.value for e in entries)}"
            )
        entry = entries[0]
        label = f"The extension {entry.name} ({entry.value})"
        try:
            factory = entry.load()
        except Exception as exc:
            raise ExtensionError(f"{label} cannot be loaded: {type(exc).__name__}: {exc}") from None
    if not callable(factory):
        raise ExtensionError(
            f"{label} is not a class or function that makes a {kind.interface.__name__}"
        )
    try:
        made = factory(settings)
    except ExtensionError:
        raise
    except Exception as exc:
        raise ExtensionError(f"{label} did not start: {type(exc).__name__}: {exc}") from None
    if not isinstance(made, kind.interface):
        raise ExtensionError(
            f"{label} made a {type(made).__name__}, not a manypens.extensions."
            f"{kind.interface.__name__}"
        )
    return made


def select(settings: Settings, found: Sequence[metadata.EntryPoint] | None = None) -> Providers:
    """The providers the settings choose (the built-in ones without a setting)."""
    found = list(metadata.entry_points(group=GROUP) if found is None else found)
    sinks = tuple(provider(KINDS["events"], name, settings, found) for name in settings.events)
    return Providers(
        auth=provider(KINDS["auth"], settings.auth, settings, found),
        images=provider(KINDS["images"], settings.images, settings, found),
        quota=provider(KINDS["quota"], settings.quota, settings, found),
        sinks=sinks,
    )


def describe(settings: Settings) -> str:
    """The providers the settings choose, for the log at the start: each by its name, built in or
    from an extension, and the receivers of events (none without a setting; the admin log is
    always there)."""

    def named(kind: str, name: str) -> str:
        return f"{name} ({'built in' if name in KINDS[kind].builtin else 'extension'})"

    sinks = ", ".join(named("events", name) for name in settings.events) or "none"
    return (
        f"auth {named('auth', settings.auth)}, images {named('images', settings.images)}, "
        f"quota {named('quota', settings.quota)}, events {sinks}"
    )
