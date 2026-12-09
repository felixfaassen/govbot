def pytest_addoption(parser):
    parser.addoption("--country", help="run against this country pack only, such as nl")
    parser.addoption("--live", action="store_true", help="call the real sources")
    parser.addoption(
        "--record", action="store_true", help="call the real sources and write fixtures"
    )
