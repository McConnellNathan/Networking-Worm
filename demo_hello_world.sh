#!/usr/bin/env bash
# Loopback demo: one observer, four nodes, and one hello-world request per direction.
set -euo pipefail

if [[ ${ISOLATION_VERIFIED:-} != 1 ]]; then
  echo 'Verify experiment isolation, then run with ISOLATION_VERIFIED=1.' >&2
  exit 2
fi

cd "$(dirname "${BASH_SOURCE[0]}")"

python3 -u - <<'PY'
import time
import webbrowser

from node import Node
from observer import ObserverService
from protocol.examples import EXAMPLES


names = ('node-a', 'node-b', 'node-c', 'node-d')
ports = (6100, 6101, 6102, 6103)
observer = ObserverService(db_path='demo_runs.sqlite', port=7000, http_port=7001)
nodes = []
run_id = None

try:
    observer.start()
    url = f'http://127.0.0.1:{observer.http_address[1]}/'
    print(f'Observer UI: {url}', flush=True)
    webbrowser.open(url)

    for name, port in zip(names, ports):
        peers = [('127.0.0.1', other_port)
                 for other_port in ports if other_port != port]
        allowed = [other_name for other_name in names if other_name != name]
        nodes.append(Node(name, port=port, peers=peers,
                          allowed_node_ids=allowed, observer=observer.address))

    # Bind every listener before any node makes outbound connections.
    for node in nodes:
        node.server.start()
    for node in nodes:
        node.start()

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = observer.live_state()['nodes']
        if len(state) == 4 and all(item['online'] for item in state.values()):
            break
        time.sleep(.05)
    else:
        raise RuntimeError('not all four nodes registered with the observer')

    for node in nodes:
        if set(node.connected_peer_ids()) != set(names) - {node.node_id}:
            raise RuntimeError(f'{node.node_id} did not connect to all three peers')

    print('Waiting for observer preflight, then sending hello world in both directions...', flush=True)
    run_id = observer.start_run()
    for source in nodes:
        for target in names:
            if target == source.node_id:
                continue
            response = source.send_code(target, EXAMPLES['hello_world'])
            print(f'{source.node_id} -> {target}: {response.status}', flush=True)
            if response.status != 'success':
                raise RuntimeError(f'hello-world request failed: {source.node_id} -> {target}')

    print('Sent 12 requests. Open the observer UI; press Ctrl-C to end the run.', flush=True)
    while not observer.shutdown_requested.wait(.25):
        pass
except KeyboardInterrupt:
    print('\nStopping demo...', flush=True)
finally:
    try:
        if (run_id is not None and not observer.shutdown_requested.is_set()
                and observer.live_state()['active_run'] == run_id):
            observer.end_run(run_id)
    finally:
        for node in reversed(nodes):
            node.close()
        observer.close()
PY
