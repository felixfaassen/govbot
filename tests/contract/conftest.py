from pathlib import Path

import pytest

COUNTRIES = Path(__file__).resolve().parents[2] / "countries"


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
