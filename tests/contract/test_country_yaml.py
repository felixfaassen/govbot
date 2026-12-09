import pytest
import yaml

SECTION = 'docs/architecture.md, section "country.yaml"'

REQUIRED = [
    "code",
    "name",
    "languages",
    "timezone",
    "laws.adapter",
    "laws.publisher",
    "laws.licence",
    "laws.index.path",
    "laws.index.refresh_at",
    "laws.cache_ttl",
    "parliament.adapter",
    "parliament.chambers",
    "parliament.publisher",
    "parliament.licence",
    "parliament.cache_ttl",
]


def lookup(config, dotted):
    value = config
    for key in dotted.split("."):
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def test_country_yaml_has_required_fields(pack):
    path = pack / "country.yaml"
    if not path.is_file():
        pytest.fail(f"countries/{pack.name}/country.yaml is missing; see {SECTION}")
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    missing = [f for f in REQUIRED if lookup(config, f) in (None, "", [], {})]
    assert not missing, (
        f"countries/{pack.name}/country.yaml lacks required field(s) "
        f"{', '.join(missing)}; see {SECTION}"
    )
    assert config["code"] == pack.name, (
        f"countries/{pack.name}/country.yaml has code {config['code']!r}, "
        f"which must equal the folder name {pack.name!r}; see {SECTION}"
    )


def test_country_yaml_member_of_names_packs(pack):
    config = yaml.safe_load((pack / "country.yaml").read_text(encoding="utf-8")) or {}
    for union in config.get("member_of") or []:
        assert (
            union != pack.name and (pack.parent / union / "country.yaml").is_file()
        ), (
            f"countries/{pack.name}/country.yaml has member_of {union!r}, which names no "
            f"other pack in countries/; see {SECTION}"
        )
