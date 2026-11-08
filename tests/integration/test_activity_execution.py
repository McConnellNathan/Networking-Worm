"""Worker output is visible locally and bounded for observer reporting."""
import pytest

pytestmark = pytest.mark.local_integration


def test_worker_output_capture_and_status_only_empty(capsys):
    from protocol.executor import execute_code

    result = execute_code("print('hello'); import sys; print('oops', file=sys.stderr)")
    assert result.status == 'success'
    assert result.stdout == 'hello\n'
    assert result.stderr == 'oops\n'
    assert 'hello' in capsys.readouterr().out
    empty = execute_code('pass')
    assert empty.status == 'success'
    assert empty.stdout is None and empty.stderr is None


def test_worker_capture_truncates_and_reports_progress():
    from protocol.executor import execute_code

    ticks = []
    result = execute_code("import time; print('x'*9000); time.sleep(1.2)", timeout=3,
                          on_slow=lambda elapsed: ticks.append(elapsed))
    assert result.stdout_truncated
    assert len(result.stdout.encode()) <= 8192
    assert ticks
