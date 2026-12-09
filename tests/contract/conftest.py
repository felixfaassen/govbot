from pathlib import Path

import pytest

COUNTRIES = Path(__file__).resolve().parents[2] / "countries"


def pytest_addoption(parser):
    parser.addoption("--country", help="run against this country pack only, such as nl")
    parser.addoption("--live", action="store_true", help="call the real sources")
    parser.addoption(
        "--record", action="store_true", help="call the real sources and write fixtures"
    )


def pytest_generate_tests(metafunc):
    if "pack" in metafunc.fixturenames:
        wanted = metafunc.config.getoption("--country")
        packs = sorted(
            p for p in COUNTRIES.iterdir() if p.is_dir() and not p.name.startswith("_")
        )
        if wanted:
            packs = [p for p in packs if p.name == wanted]
            if not packs:
                raise pytest.UsageError(f"no country pack countries/{wanted}/")
        metafunc.parametrize("pack", packs, ids=lambda p: p.name)
