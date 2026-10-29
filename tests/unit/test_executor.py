"""Launch failures are tested without actually executing submitted code."""

from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("error", [OSError("cannot launch"), ValueError("embedded null byte")])
def test_launch_failure_returns_failure_status(monkeypatch, error):
    """OS and argument errors must become failure results before a worker starts."""
    from protocol import executor

    monkeypatch.setattr(executor.subprocess, "Popen", Mock(side_effect=error))
    result = executor.execute_code("print('hello')", timeout=1)

    assert result.status == "failure"
    assert result.error
