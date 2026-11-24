"""Explicit infection is a peer protocol event, never an execution side effect."""
import io


def test_infection_messages_round_trip():
    from protocol.framing import read_message, write_message
    from protocol.messages import InfectionRequest, InfectionAck

    stream = io.BytesIO()
    request = InfectionRequest('r1', 'sender')
    ack = InfectionAck('r1', 'receiver')
    write_message(stream, request)
    write_message(stream, ack)
    stream.seek(0)
    assert read_message(stream) == request
    assert read_message(stream) == ack


def test_node_infection_is_idempotent_and_notifies_observer():
    from unittest.mock import Mock
    import node

    instance = node.Node('receiver', port=0)
    reporter = Mock()
    instance._reporter = reporter
    try:
        assert instance.health == 'healthy'
        instance._infect('sender')
        instance._infect('sender')
        assert instance.health == 'infected'
        reporter.changed.assert_called_once()
    finally:
        instance._reporter = None
        instance.close()


def test_infection_request_carries_its_target_service_on_the_wire():
    from protocol.framing import read_message, write_message
    from protocol.messages import InfectionRequest

    stream = io.BytesIO()
    targeted = InfectionRequest('r1', 'sender', 'database')
    untargeted = InfectionRequest('r2', 'sender')  # service defaults to None
    write_message(stream, targeted)
    write_message(stream, untargeted)
    stream.seek(0)
    assert read_message(stream) == targeted
    assert read_message(stream).service is None


def test_untargeted_infection_infects_any_node():
    import node
    instance = node.Node('receiver', port=0)
    try:
        assert instance._infect('sender') is True  # service defaults to None
        assert instance.health == 'infected'
    finally:
        instance.close()


def test_targeted_infection_lands_only_on_a_node_running_the_service():
    import node
    vulnerable = node.Node('vuln', port=0, services=['database'])
    immune = node.Node('immune', port=0, services=['web'])
    try:
        # Reachable, but not running the targeted service: stays healthy.
        assert immune._infect('attacker', service='database') is False
        assert immune.health == 'healthy'
        # Runs the service: infected, and the attempt reports success.
        assert vulnerable._infect('attacker', service='database') is True
        assert vulnerable.health == 'infected'
    finally:
        vulnerable.close()
        immune.close()


def test_seed_infection_ignores_the_service_requirement():
    import node
    # A seed runs nothing yet targets a service; it is still infected out of band.
    instance = node.Node('seed', port=0, services=[], infection_service='database')
    try:
        assert instance._infect(None) is True
        assert instance.health == 'infected'
    finally:
        instance.close()
