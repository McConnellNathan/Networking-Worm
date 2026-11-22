"""Infections are swappable by name; a C infection is a child process on text lines."""
import sys
import textwrap
from unittest.mock import Mock

import pytest


class FakeNode:
    """Just the part of a node an infection may use."""

    node_id = 'me'

    def __init__(self, linked, failing=()):
        self.linked, self.failing, self.sent = list(linked), set(failing), []

    def connected_peer_ids(self):
        return list(self.linked)

    def send_infection(self, peer_id):
        if peer_id in self.failing:
            raise ConnectionError('peer went away')
        self.sent.append(peer_id)


def stand_in(tmp_path, body):
    """A tiny Python program playing the role of a compiled C infection."""
    script = tmp_path / 'infection.py'
    script.write_text(textwrap.dedent(body))
    return [sys.executable, '-I', str(script)]


def test_registry_loads_known_names_and_rejects_everything_else():
    import infections
    assert set(infections.NAMES) == {'none', 'flood', 'flood-c', 'scan-c'}
    for name in infections.NAMES:
        assert callable(infections.load(name).on_infected)
    for bad in ('nope', '../flood', 'os.system', '', None):
        with pytest.raises(ValueError):
            infections.load(bad)


def test_none_sends_nothing():
    import infections
    node = FakeNode(['b', 'c'])
    infections.load('none').on_infected(node)
    assert node.sent == []


def test_flood_sends_once_to_every_linked_node_and_survives_a_dead_peer():
    import infections
    node = FakeNode(['b', 'c', 'd'], failing={'c'})
    infections.load('flood').on_infected(node)
    assert node.sent == ['b', 'd']


def test_process_infection_tells_the_child_its_links_and_obeys_its_infect_lines(tmp_path):
    from infections.process import ProcessInfection
    received = tmp_path / 'received.txt'
    command = stand_in(tmp_path, f'''
        import sys
        lines = [line.strip() for line in sys.stdin]
        open({str(received)!r}, 'w').write('|'.join(lines))
        for line in lines:
            if line.startswith('peer '):
                print('infect ' + line[5:], flush=True)
    ''')
    node = FakeNode(['b', 'c'])
    ProcessInfection(command).on_infected(node)
    assert received.read_text() == 'infected|peer b|peer c|go'
    assert node.sent == ['b', 'c']


def test_process_infection_ignores_unlinked_names_and_unknown_lines(tmp_path, caplog):
    from infections.process import ProcessInfection
    command = stand_in(tmp_path, '''
        print('infect stranger')
        print('rm -rf /')
        print('infect b extra words')
        print('infect b')
    ''')
    node = FakeNode(['b'])
    with caplog.at_level('WARNING'):
        ProcessInfection(command).on_infected(node)
    assert node.sent == ['b']
    assert 'stranger' in caplog.text


def test_process_infection_survives_crash_missing_binary_and_dead_peer(tmp_path, caplog):
    from infections.process import ProcessInfection
    crash = stand_in(tmp_path, '''
        import sys
        print('infect b', flush=True)
        print('infect c', flush=True)
        sys.exit(3)
    ''')
    node = FakeNode(['b', 'c'], failing={'b'})
    with caplog.at_level('WARNING'):
        ProcessInfection(crash).on_infected(node)
        ProcessInfection([str(tmp_path / 'missing-binary')]).on_infected(node)
    assert node.sent == ['c']
    assert 'exit' in caplog.text and 'could not start' in caplog.text


def test_process_infection_is_killed_at_its_timeout(tmp_path, caplog):
    import time
    from infections.process import ProcessInfection
    hang = stand_in(tmp_path, '''
        import time
        print('infect b', flush=True)
        time.sleep(60)
    ''')
    node = FakeNode(['b'])
    started = time.monotonic()
    with caplog.at_level('WARNING'):
        ProcessInfection(hang, timeout=0.5).on_infected(node)
    assert time.monotonic() - started < 10
    assert node.sent == ['b']
    assert 'timed out' in caplog.text


def test_c_reference_infection_floods_its_links(tmp_path):
    """Compile the shipped C reference when a compiler exists; it must flood."""
    import shutil
    import subprocess
    from pathlib import Path
    from infections.process import ProcessInfection
    compiler = shutil.which('cc') or shutil.which('gcc')
    if compiler is None:
        pytest.skip('no C compiler on this machine')
    source = Path(__file__).resolve().parents[2] / 'infections' / 'flood.c'
    binary = tmp_path / 'flood'
    subprocess.run([compiler, '-Wall', '-Werror', '-o', str(binary), str(source)], check=True)
    node = FakeNode(['b', 'c'])
    ProcessInfection([str(binary)]).on_infected(node)
    assert node.sent == ['b', 'c']


# --- discovery infections ---------------------------------------------------

class FakeDiscoveryNode:
    """Just the part of a node a discovery infection may use."""

    node_id = 'me'

    def __init__(self, candidates):
        self.scan_candidates = tuple(candidates)
        self.infected = []

    def infect_endpoint(self, host, port):
        self.infected.append((host, port))
        return 'peer'


def test_discovery_infection_offers_candidates_and_obeys_infect_endpoint(tmp_path):
    from infections.discovery import DiscoveryInfection
    received = tmp_path / 'received.txt'
    command = stand_in(tmp_path, f'''
        import sys
        lines = [line.strip() for line in sys.stdin]
        open({str(received)!r}, 'w').write('|'.join(lines))
        for line in lines:
            if line.startswith('candidate '):
                _, ip, port = line.split()
                print(f'infect {{ip}} {{port}}', flush=True)
    ''')
    node = FakeDiscoveryNode([('127.0.0.1', 5001), ('127.0.0.1', 5002)])
    DiscoveryInfection(command).on_infected(node)
    assert received.read_text() == (
        'infected|candidate 127.0.0.1 5001|candidate 127.0.0.1 5002|go'
    )
    assert node.infected == [('127.0.0.1', 5001), ('127.0.0.1', 5002)]


def test_discovery_infection_only_infects_offered_candidates(tmp_path, caplog):
    from infections.discovery import DiscoveryInfection
    command = stand_in(tmp_path, '''
        print('infect 10.9.9.9 5001')       # never offered as a candidate
        print('rm -rf /')                    # not an infect line
        print('infect 127.0.0.1 notaport')   # unparseable port
        print('infect 127.0.0.1 5001')       # the one real candidate
    ''')
    node = FakeDiscoveryNode([('127.0.0.1', 5001)])
    with caplog.at_level('WARNING'):
        DiscoveryInfection(command).on_infected(node)
    assert node.infected == [('127.0.0.1', 5001)]
    assert '10.9.9.9' in caplog.text


def test_c_scan_infection_connect_scans_and_reports_only_open_ports(tmp_path):
    """Compile the shipped C scanner; it must infect open ports and skip closed."""
    import shutil
    import socket
    import subprocess
    from pathlib import Path
    from infections.discovery import DiscoveryInfection
    compiler = shutil.which('cc') or shutil.which('gcc')
    if compiler is None:
        pytest.skip('no C compiler on this machine')
    source = Path(__file__).resolve().parents[2] / 'infections' / 'scan.c'
    binary = tmp_path / 'scan'
    subprocess.run(
        [compiler, '-O2', '-Wall', '-Werror', '-o', str(binary), str(source)], check=True
    )
    listener = socket.create_server(('127.0.0.1', 0))
    open_port = listener.getsockname()[1]
    spare = socket.socket()
    spare.bind(('127.0.0.1', 0))
    closed_port = spare.getsockname()[1]
    spare.close()  # now nothing listens there
    node = FakeDiscoveryNode([('127.0.0.1', open_port), ('127.0.0.1', closed_port)])
    try:
        DiscoveryInfection([str(binary)]).on_infected(node)
    finally:
        listener.close()
    assert ('127.0.0.1', open_port) in node.infected
    assert ('127.0.0.1', closed_port) not in node.infected


# --- the node side ---------------------------------------------------------

def wait_for(predicate, timeout=3):
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_node_runs_its_infection_once_off_the_calling_thread():
    import threading
    import node
    seen = []
    infection = Mock()
    infection.on_infected.side_effect = lambda n: seen.append(threading.current_thread())
    instance = node.Node('a', port=0, infection=infection)
    try:
        instance._infect('sender')
        instance._infect('sender')
        assert wait_for(lambda: seen)
        infection.on_infected.assert_called_once_with(instance)
        assert seen[0] is not threading.current_thread()
    finally:
        instance.close()


def test_a_failing_infection_never_breaks_the_node(caplog):
    import node
    infection = Mock()
    infection.on_infected.side_effect = RuntimeError('bug in the infection')
    instance = node.Node('a', port=0, infection=infection)
    try:
        with caplog.at_level('ERROR'):
            instance._infect('sender')
            assert wait_for(lambda: 'bug in the infection' in caplog.text)
        assert instance.health == 'infected'
    finally:
        instance.close()


def test_initially_infected_node_becomes_infected_when_the_experiment_starts():
    import node
    chosen = node.Node('a', port=0, initially_infected=True)
    other = node.Node('b', port=0)
    try:
        assert chosen.health == 'healthy', 'not infected when the process starts'
        chosen.on_run_started()
        other.on_run_started()
        assert chosen.health == 'infected'
        assert other.health == 'healthy'
    finally:
        chosen.close()
        other.close()


def test_cli_selects_infection_by_name_and_rejects_unknown_names():
    import node
    args = node.parse_args(['--node-id', 'a', '--infection', 'flood', '--initially-infected'])
    assert args.infection == 'flood' and args.initially_infected
    defaults = node.parse_args(['--node-id', 'a'])
    assert defaults.infection == 'none' and not defaults.initially_infected
    with pytest.raises(SystemExit):
        node.parse_args(['--node-id', 'a', '--infection', 'nope'])


def test_reporter_tells_the_node_when_the_run_is_active():
    from protocol.observer_client import ObserverReporter
    node = Mock()
    node.node_id = 'a'
    reporter = ObserverReporter(node, ('127.0.0.1', 7000))
    sock = Mock()
    assert reporter._handle_command(sock, {'type': 'start_run', 'run_id': 'r1'}) is False
    node.on_run_started.assert_not_called()
    assert reporter._handle_command(sock, {'type': 'run_active', 'run_id': 'other'}) is False
    node.on_run_started.assert_not_called()
    assert reporter._handle_command(sock, {'type': 'run_active', 'run_id': 'r1'}) is False
    node.on_run_started.assert_called_once_with()
