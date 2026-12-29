VIRTUAL_CLOCK = ("test_end_to_end.py", "test_standing_still.py")


def pytest_collection_modifyitems(items):
    """Runs tests on a virtual clock last: once set, NetworkTables' clock can't be restarted."""
    items.sort(key=lambda item: item.path.name in VIRTUAL_CLOCK)
