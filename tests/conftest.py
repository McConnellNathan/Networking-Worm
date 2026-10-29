"""Shared pytest hooks for the protocol suite.

Unit tests run by default. Tests marked ``local_integration`` are still collected,
but skipped unless ``--run-local-integration`` is supplied. This prevents a normal
test run from opening listeners or executing submitted Python source.
"""

import pytest


def pytest_addoption(parser):
    """Register the command-line switch used to enable local integration tests."""
    parser.addoption(
        "--run-local-integration", action="store_true", default=False,
        help="Run local socket/subprocess tests; no VMs or containers are started.",
    )


def pytest_collection_modifyitems(config, items):
    """Apply the opt-in gate after collection, before any fixtures are created."""
    if config.getoption("--run-local-integration"):
        return
    skip = pytest.mark.skip(reason="requires --run-local-integration")
    for item in items:
        if "local_integration" in item.keywords:
            item.add_marker(skip)
