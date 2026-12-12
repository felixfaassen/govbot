"""Country configuration: loads and validates countries/<code>/country.yaml."""

import importlib
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

SECTION = 'docs/architecture.md, section "country.yaml"'


def countries_dir() -> Path:
    # shortcut: the packs live next to src/ and are not part of the wheel; set GOVBOT_COUNTRIES
    # when running from elsewhere, until the packs ship inside the package
    return Path(
        os.environ.get("GOVBOT_COUNTRIES")
        or Path(__file__).resolve().parents[3] / "countries"
    )


# None marks a leaf; a dict lists the allowed keys below it. Keys under cache_ttl and
# pattern_only are host names, so those maps are checked by value type only.
_SHAPE: dict[str, Any] = {
    "code": None,
    "name": None,
    "languages": None,
    "timezone": None,
    "member_of": None,
    "laws": {
        "adapter": None,
        "publisher": None,
        "licence": None,
        "index": {"path": None, "refresh_at": None},
        "cache_ttl": None,
        "extra_tools": None,
    },
    "parliament": {
        "adapter": None,
        "chambers": None,
        "publisher": None,
        "licence": None,
        "cache_ttl": None,
        "files": {"hosts": None},
        "index": {"path": None},
        "skip_tools": None,
    },
    "council": {
        "adapter": None,
        "publisher": None,
        "licence": None,
        "cache_ttl": None,
        "index": {"path": None},
    },
    "links": {"pattern_only": None},
}
_OPTIONAL = {
    "member_of",
    "links",
    "links.pattern_only",
    "laws.extra_tools",
    "parliament.files",
    "parliament.index",
    "parliament.skip_tools",
    "council",
    "council.index",
}


class ConfigError(Exception):
    pass


def _check(data: Any, shape: dict[str, Any], prefix: str) -> None:
    if not isinstance(data, dict):
        raise ConfigError(f"{prefix or 'the file'} must be a mapping; see {SECTION}")
    for key in data:
        if key not in shape:
            raise ConfigError(f"unknown key {prefix}{key}; see {SECTION}")
    for key, sub in shape.items():
        name = prefix + key
        if key not in data or data[key] in (None, "", [], {}):
            if name in _OPTIONAL and (key not in data or not isinstance(sub, dict)):
                continue
            raise ConfigError(f"missing value {name}; see {SECTION}")
        if isinstance(sub, dict):
            _check(data[key], sub, name + ".")


@dataclass(frozen=True)
class CountryConfig:
    code: str
    data: dict[str, Any]
    root: Path

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.data["timezone"])

    def today(self) -> date:
        return datetime.now(self.tz).date()

    def section(self, server: str) -> dict[str, Any]:
        return self.data[server]

    def cache_ttl(self, server: str) -> dict[str, int]:
        return {host: int(ttl) for host, ttl in self.data[server]["cache_ttl"].items()}

    def adapter_class(self, server: str) -> type:
        sys.path.insert(0, str(self.root.parent))  # makes "countries.<code>" importable
        module, _, name = self.data[server]["adapter"].partition(":")
        return getattr(importlib.import_module(module), name)

    def extra_tools(self, server: str) -> list[str]:
        return self.data[server].get("extra_tools") or []

    def skip_tools(self, server: str) -> list[str]:
        return (self.data.get(server) or {}).get("skip_tools") or []

    @property
    def member_of(self) -> list[str]:
        return self.data.get("member_of") or []

    @property
    def pattern_only(self) -> dict[str, str]:
        return (self.data.get("links") or {}).get("pattern_only") or {}


def load(code: str) -> CountryConfig:
    root = countries_dir()
    path = root / code / "country.yaml"
    if not path.is_file():
        raise ConfigError(f"no country pack at {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    _check(data, _SHAPE, "")
    if data["code"] != code:
        raise ConfigError(
            f"{path} has code {data['code']!r}, expected {code!r}; see {SECTION}"
        )
    ZoneInfo(data["timezone"])  # raises on an unknown zone
    for union in data.get("member_of") or []:
        if union == code or not (root / union / "country.yaml").is_file():
            raise ConfigError(
                f"{path} has member_of {union!r}, which names no other pack; see {SECTION}"
            )
    return CountryConfig(code=code, data=data, root=root)
