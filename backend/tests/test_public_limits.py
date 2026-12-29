"""What a caller without an account can make the panel hold, read or store."""
import ast
import hashlib
import hmac
import inspect
import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
import requests
import simple_websocket
from simple_websocket import Client, ConnectionClosed
from werkzeug.serving import BaseWSGIServer

from app import db, limiter, socket_guard
from app.agent_gateway import init_agent_gateway
from app.api import error_logs, pairing, servers_agents
from app.bootstrap.http import PUBLIC_BODY_LIMITS
from app.middleware import api_analytics
from app.models.error_log import ErrorLog
from app.models.pending_agent import PendingAgent
from app.models.server import Server
from app.services import agent_registry as registry_module
from app.services import error_log_service, pairing_service
from app.services.agent_registry import agent_registry
from app.sockets import init_socketio
from factories import headers_for, make_user
from test_auth_decorator_boundaries import AUTHENTICATING_POLICIES
from test_route_authz_static import (
    PUBLIC_ALT_AUTH, _module_functions, _mutating_rules,
)

THREADS = 6  # stands in for gunicorn's --threads


class _PooledServer(BaseWSGIServer):
    """A server with a fixed number of threads, like the one in production."""
    multithread = True

    def __init__(self, app):
        super().__init__('127.0.0.1', 0, app)
        self.pool = ThreadPoolExecutor(THREADS)

    def process_request(self, request, client_address):
        self.pool.submit(self._serve, request, client_address)

    def _serve(self, request, client_address):
        try:
            self.finish_request(request, client_address)
        except Exception:  # noqa: BLE001 - a dropped connection
            pass
        finally:
            self.shutdown_request(request)


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch):
    monkeypatch.setattr(limiter, 'enabled', False)


@pytest.fixture
def panel(app, monkeypatch):
    """The real app behind a real server, with a short deadline."""
    # Socket.IO follows the app created last, which another test file may have made.
    monkeypatch.setattr(app, 'wsgi_app', app.wsgi_app)
    init_agent_gateway(init_socketio(app))
    guard = socket_guard._guard
    monkeypatch.setattr(guard, 'GRACE_SECONDS', 1.5)
    monkeypatch.setattr(guard, 'total', 3)
    monkeypatch.setattr(guard, 'per_address', 2)
    server = _PooledServer(app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f'127.0.0.1:{server.server_port}'
    threading.Thread(target=server.shutdown, daemon=True).start()


def _open(panel, **headers):
    return Client(f'ws://{panel}/socket.io/?EIO=4&transport=websocket', headers=headers)


def _answers(panel):
    return requests.get(f'http://{panel}/api/v1/system/health', timeout=5).status_code


def _wait_for_close(client, seconds=6):
    """Read until the server hangs up. Pings are left unanswered."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            client.receive(timeout=0.2)
        except ConnectionClosed:
            return True
    return False


def _readers():
    """The websocket library starts one thread per connection to read it."""
    return [t for t in threading.enumerate()
            if getattr(getattr(t, '_target', None), '__qualname__', '') == 'Base._thread'
            and isinstance(t._target.__self__, simple_websocket.Server)]


def _idle(guard, seconds=6):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not guard._waiting and not guard._eio.sockets:
            return True
        time.sleep(0.05)
    return False


def test_connections_that_never_sign_in_are_closed(panel):
    clients = [_open(panel) for _ in range(3)]
    clients[0].send('40/agent,')            # opens the agent namespace, says nothing
    clients[1].send('40{"token":"nope"}')   # refused by the panel namespace
    assert all(_wait_for_close(client) for client in clients)
    assert _idle(socket_guard._guard)
    assert _answers(panel) == 200


def test_a_client_that_ignores_the_goodbye_does_not_keep_the_thread(panel):
    """The close frame is only a request. Hostile clients never answer it."""
    socket_guard._guard.total = THREADS
    host, port = panel.split(':')
    raw = []
    for _ in range(THREADS):
        sock = socket.create_connection((host, int(port)))
        sock.sendall((
            f'GET /socket.io/?EIO=4&transport=websocket HTTP/1.1\r\nHost: {panel}\r\n'
            'Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n'
            'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n').encode())
        raw.append(sock)
    assert _idle(socket_guard._guard)
    assert _answers(panel) == 200  # with every thread taken this would time out
    deadline = time.time() + 3
    while time.time() < deadline and _readers():
        time.sleep(0.05)
    assert not _readers()
    for sock in raw:
        sock.close()


def test_only_so_many_connections_may_wait(panel):
    waiting = [_open(panel) for _ in range(3)]
    with pytest.raises(Exception):
        _open(panel)
    assert _answers(panel) == 200
    assert all(_wait_for_close(client) for client in waiting)
    _open(panel).close()


def test_polling_connections_are_counted_and_closed(panel):
    url = f'http://{panel}/socket.io/?EIO=4&transport=polling'
    assert all(requests.get(url, timeout=5).text.startswith('0{') for _ in range(3))
    assert requests.get(url, timeout=5).status_code == 401
    assert _idle(socket_guard._guard)


def _say(client, event, data, namespace=''):
    client.send(f'42{namespace}{json.dumps([event, data])}')


def _hear(client, expected, seconds=5):
    deadline = time.time() + seconds
    while time.time() < deadline:
        message = client.receive(timeout=0.5)
        if message == '2':
            client.send('3')
        elif message and expected in message:
            return message
    raise AssertionError(f'never heard {expected!r}')


@pytest.fixture
def agent(app, db_session, monkeypatch):
    registry_module._auth_attempts.clear()
    key, secret = Server.generate_api_credentials()
    server = Server(name='guarded', agent_id='agent-guarded')
    server.set_api_key(key)
    db.session.add(server)
    db.session.commit()
    monkeypatch.setattr(Server, 'get_api_secret', lambda self: secret)

    def sign_in(**changes):
        timestamp = int(time.time() * 1000)
        nonce = f'nonce-{time.perf_counter_ns()}'
        message = f'{server.agent_id}:{timestamp}:{nonce}'
        return {
            'agent_id': server.agent_id, 'api_key_prefix': server.api_key_prefix,
            'timestamp': timestamp, 'nonce': nonce,
            'signature': hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest(),
            **changes}
    yield sign_in
    registry_module._auth_attempts.clear()
    with agent_registry._lock:
        agent_registry._agents.clear()
        agent_registry._socket_to_server.clear()


def test_a_signed_in_agent_stays_connected(panel, agent):
    client = _open(panel)
    client.send('40/agent,')
    _hear(client, '40/agent')
    _say(client, 'auth', agent(), '/agent,')
    assert 'auth_ok' in _hear(client, 'auth_')
    assert not socket_guard._guard._waiting
    assert not _wait_for_close(client, seconds=3)
    client.close()


def test_a_signed_in_browser_stays_connected(panel, db_session):
    token = headers_for(make_user(db_session))['Authorization'].split()[1]
    client = _open(panel)
    client.send('40' + json.dumps({'token': token}))
    _hear(client, '"connected"')
    assert not _wait_for_close(client, seconds=3)
    client.close()


def test_a_refused_agent_hears_why_and_is_disconnected(panel, agent):
    client = _open(panel)
    client.send('40/agent,')
    _hear(client, '40/agent')
    _say(client, 'auth', agent(signature='0' * 64), '/agent,')
    started = time.time()
    assert 'auth_fail' in _hear(client, 'auth_')
    assert _wait_for_close(client)
    assert time.time() - started < 1  # not left to the deadline


def test_one_address_cannot_use_every_place(panel, monkeypatch):
    """Behind nginx every connection comes from 127.0.0.1, so the address has to
    come from the header the proxy sets."""
    from werkzeug.middleware.proxy_fix import ProxyFix
    guard = socket_guard._guard
    monkeypatch.setattr(guard, '_fix_address', ProxyFix(lambda *a: None, x_for=1, x_host=0))
    noisy = {'X-Forwarded-For': '203.0.113.9'}
    first = [_open(panel, **noisy) for _ in range(2)]
    with pytest.raises(Exception):
        _open(panel, **noisy)
    other = _open(panel, **{'X-Forwarded-For': '198.51.100.4'})
    for client in [*first, other]:
        client.close()


@pytest.mark.parametrize('changes', [
    {'timestamp': 'soon'}, {'timestamp': None}, {'timestamp': [1]}, {'agent_id': {'a': 1}},
    {'signature': 7}, {'nonce': ['x']}, {'signature': '\u00e9' * 64},
])
def test_an_agent_sign_in_with_odd_types_is_refused(app, client, agent, changes):
    answer = client.post('/api/v1/agent/connect', json=agent(**changes))
    assert answer.status_code in (400, 401)


def test_agent_sign_in_that_is_not_an_object_is_refused(client):
    registry_module._auth_attempts.clear()
    assert client.post('/api/v1/agent/connect', json=['x']).status_code == 400


# -- pairing -----------------------------------------------------------------

KEY = 'ab' * 32
OTHER_KEY = 'cd' * 32


def _enroll(client, **changes):
    return client.post('/api/v1/pairing/enroll', json={
        'pubkey': KEY, 'passphrase': 'pass1234', 'machine_id': 'machine-1', **changes})


@pytest.mark.parametrize('changes', [
    {'pubkey': 'ab' * 40}, {'pubkey': 'zz' * 32}, {'pubkey': 7}, {'passphrase': 'x' * 73},
    {'passphrase': ['a', 'b', 'c', 'd']}, {'machine_id': 'm' * 129}, {'machine_id': {'a': 1}},
])
def test_enrolling_with_odd_fields_is_refused(client, db_session, changes):
    assert _enroll(client, **changes).status_code == 400
    assert PendingAgent.query.count() == 0


def test_host_facts_are_flat_and_bounded(client, db_session):
    facts = {'hostname': 'h' * 5000, 'cpu_cores': 4, 'nested': {'a': [1]},
             **{f'more{i}': i for i in range(100)}}
    assert _enroll(client, system_info=facts).status_code == 201
    kept = PendingAgent.query.one().system_info
    assert len(kept) == pairing_service.MAX_INFO_FIELDS
    assert len(kept['hostname']) == pairing_service.MAX_INFO_TEXT
    assert kept['cpu_cores'] == 4 and 'nested' not in kept


def test_another_key_does_not_remove_a_waiting_agent(client, db_session):
    mine = _enroll(client).get_json()
    assert _enroll(client, pubkey=OTHER_KEY).status_code == 201
    assert pairing_service.poll(mine['enrollment_id'], mine['enrollment_secret'])[
        'status'] == 'pending'


def test_the_same_agent_enrolling_again_replaces_its_entry(client, db_session):
    first = _enroll(client).get_json()
    second = _enroll(client).get_json()
    assert first['enrollment_id'] != second['enrollment_id']
    assert [row.enrollment_id for row in PendingAgent.query.all()] == [second['enrollment_id']]


@pytest.fixture
def quick_poll(monkeypatch):
    monkeypatch.setattr(pairing_service, 'poll_places', pairing_service.PollPlaces())
    monkeypatch.setattr(pairing, 'POLL_INTERVAL', 0.01)
    return pairing_service.poll_places


def _poll(client, enrollment):
    return client.get('/api/v1/pairing/poll', headers={
        'X-Enrollment-Id': enrollment['enrollment_id'],
        'X-Enrollment-Secret': enrollment['enrollment_secret']})


def test_an_agent_over_the_cap_is_told_to_come_back(client, db_session, quick_poll):
    enrollment = _enroll(client).get_json()
    assert all(quick_poll.take(enrollment['enrollment_id']) for _ in range(2))
    started = time.time()
    answer = _poll(client, enrollment)
    assert answer.status_code == 429 and answer.headers['Retry-After'] == '5'
    assert time.time() - started < 5


def test_the_cap_also_holds_across_enrollments(quick_poll, monkeypatch):
    monkeypatch.setattr(pairing_service, 'share_of_threads', lambda percent: 3)
    assert [quick_poll.take(f'e{i}') for i in range(4)] == [True, True, True, False]
    quick_poll.leave('e0')
    assert quick_poll.take('e9')


def test_a_claimed_agent_is_answered_even_over_the_cap(client, db_session, quick_poll,
                                                       monkeypatch):
    enrollment = _enroll(client).get_json()
    for _ in range(2):
        quick_poll.take(enrollment['enrollment_id'])
    monkeypatch.setattr(pairing_service, 'poll', lambda *a, **k: {'status': 'claimed'})
    assert _poll(client, enrollment).get_json() == {'status': 'claimed'}


def test_waiting_gives_the_place_back(client, db_session, quick_poll, monkeypatch):
    enrollment = _enroll(client).get_json()
    answers = iter([{'status': 'pending'}, {'status': 'pending'}, {'status': 'claimed'}])
    monkeypatch.setattr(pairing_service, 'poll', lambda *a, **k: next(answers))
    assert _poll(client, enrollment).status_code == 200
    assert quick_poll._taken == {}


# -- client error reports ----------------------------------------------------

def test_a_large_error_context_is_cut(app, db_session):
    entry, _ = error_log_service.record_error(
        source='frontend', message='boom', context={'stack': 'x' * 100_000})
    assert len(entry.context_json) < error_log_service.MAX_CONTEXT_LEN * 2
    assert 'truncated' in entry.get_context()


def test_addresses_that_went_quiet_are_forgotten(monkeypatch):
    monkeypatch.setattr(error_logs, '_client_hits', type(error_logs._client_hits)(
        error_logs.deque))
    monkeypatch.setattr(error_logs, '_last_sweep', 0.0)
    clock = [1000.0]
    monkeypatch.setattr(error_logs.time, 'time', lambda: clock[0])
    for i in range(50):
        error_logs._client_rate_limited(f'10.0.0.{i}')
    clock[0] += error_logs.CLIENT_RATE_WINDOW * 3
    error_logs._client_rate_limited('10.0.1.1')
    assert list(error_logs._client_hits) == ['10.0.1.1']


# -- body sizes --------------------------------------------------------------

def _needs_a_sign_in(view, unwrapped):
    if getattr(view, '_sk_authz', None):
        return True
    function = _module_functions(inspect.getsourcefile(unwrapped))[unwrapped.__name__]
    names = set()
    for decorator in function.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        names.add(getattr(target, 'attr', getattr(target, 'id', '')))
    return bool(names & (AUTHENTICATING_POLICIES | {'jwt_required'}))


def test_every_public_route_has_a_body_limit(app):
    missing = sorted({
        f'{rule.rule} ({rule.endpoint})' for rule, view, unwrapped in _mutating_rules(app)
        if (rule.endpoint in PUBLIC_ALT_AUTH or not _needs_a_sign_in(view, unwrapped))
        and rule.endpoint not in PUBLIC_BODY_LIMITS})
    assert not missing, (
        'Anyone can send these routes 100 MB. Add them to PUBLIC_BODY_LIMITS in '
        'app/bootstrap/http.py:\n  ' + '\n  '.join(missing))


def test_body_limits_name_routes_that_exist(app):
    from app.bootstrap.http import PUBLIC_BODY_LIMITS as limits
    assert set(limits) <= set(app.view_functions)


@pytest.mark.parametrize('path', [
    '/api/v1/auth/login', '/api/v1/pairing/enroll', '/api/v1/agent/connect',
    '/api/v1/error-logs/client', '/api/v1/servers/register',
])
def test_a_large_body_is_refused(client, path):
    body = json.dumps({'message': 'x' * (70 * 1024)})
    answer = client.post(path, data=body, content_type='application/json')
    assert answer.status_code in (400, 413)
    assert client.post(path, data=body, content_type='application/json',
                       headers={'Content-Length': str(90 * 1024 * 1024)}).status_code in (400, 413)


def test_an_agent_result_is_not_read_before_the_token(client):
    from flask import Request
    with patch.object(Request, 'get_json', side_effect=AssertionError('read')):
        assert client.post('/api/v1/agent/result', json={'command_id': 'x'}).status_code == 404


# -- what gets stored or fetched per request ---------------------------------

@pytest.fixture
def rows(monkeypatch):
    buffer = []
    monkeypatch.setattr(api_analytics, '_log_buffer', buffer)
    return buffer


def test_made_up_paths_are_not_stored(client, rows):
    assert client.get('/api/v1/no/such/thing').status_code == 404
    assert rows == []


def test_tokens_in_paths_are_not_stored(client, rows):
    client.get('/api/v1/admin/invitations/validate/very-secret-token')
    assert [row['endpoint'] for row in rows] == ['/api/v1/admin/invitations/validate/<token>']


def test_api_answers_are_not_cached(client):
    assert client.get('/api/v1/system/health').headers['Cache-Control'] == 'no-store'


def test_a_failed_release_lookup_is_not_repeated(client, monkeypatch):
    monkeypatch.setattr(servers_agents, '_releases_cache', {'data': None, 'expires': None})
    with patch.object(servers_agents.requests, 'get', side_effect=OSError('down')) as get:
        assert [client.get('/api/v1/servers/agent/version').status_code
                for _ in range(3)] == [503] * 3
    assert get.call_count == 1


def test_checksums_are_fetched_once_per_release(client, monkeypatch):
    monkeypatch.setattr(servers_agents, '_checksums_cache', {'data': None, 'expires': None})
    release = {'version': '1.0.0', 'assets': {'checksums': 'https://example/1'}}
    monkeypatch.setattr(servers_agents, '_get_latest_agent_release', lambda: release)
    with patch.object(servers_agents.requests, 'get') as get:
        get.return_value.text = 'one'
        for _ in range(3):
            assert client.get('/api/v1/servers/agent/checksums').get_data() == b'one'
        assert get.call_count == 1
        release['assets'] = {'checksums': 'https://example/2'}
        get.side_effect = OSError('down')
        for _ in range(2):
            assert client.get('/api/v1/servers/agent/checksums').status_code == 503
        assert get.call_count == 2
