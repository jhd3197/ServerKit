"""The File Manager stops at a non-admin's own services.

The allowed roots hold every service's files, and the panel reads and writes
them as root. ``files.read`` alone used to open all of it, and ``files.write``
could put a file anywhere under /srv, /opt or /home.
"""
import io
import os
import threading

import pytest

from app import db
from app.models.workspace import ResourceGrant
from app.services.file_service import FileService

from factories import headers_for, make_application, make_user

API = '/api/v1/files'


@pytest.fixture
def host(app, tmp_path, monkeypatch):
    """Two services on one server: ``mine`` and ``victim``."""
    base = tmp_path / 'srv'
    base.mkdir()
    monkeypatch.setattr(FileService, 'ALLOWED_ROOTS', [os.path.realpath(base)])
    monkeypatch.setattr(FileService, 'PROTECTED_ROOTS', [])
    monkeypatch.setattr(FileService, 'READ_ONLY_ROOTS', [])
    dev = make_user(db, role='developer')
    rows = {}
    for name, owner in (('mine', dev), ('victim', make_user(db, role='developer'))):
        root = base / name
        (root / '.git').mkdir(parents=True)
        (root / '.git' / 'config').write_text('[core]')
        (root / '.env').write_text(f'SECRET={name}')
        rows[name] = make_application(db, name=name, root_path=str(root), user_id=owner.id)
    (base / 'loose.txt').write_text('no service')
    return {'base': base, 'dev': dev, 'rows': rows, 'headers': headers_for(dev)}


def _calls(client, headers, path, spare):
    """Every route that takes a path, aimed at *path*."""
    def post(url, **body):
        return client.post(f'{API}/{url}', json=body, headers=headers)

    def get(url):
        response = client.get(f'{API}/{url}', headers=headers)
        response.close()  # Windows cannot rename a file that is still open
        return response
    folder = os.path.dirname(path)
    return {
        'browse': get(f'browse?path={folder}'),
        'info': get(f'info?path={path}'),
        'read': get(f'read?path={path}'),
        'download': get(f'download?path={path}'),
        'search': get(f'search?directory={folder}&pattern=env'),
        'analyze': get(f'analyze?path={folder}'),
        'type-breakdown': get(f'type-breakdown?path={folder}'),
        'disk-usage': get(f'disk-usage?path={folder}'),
        'write': post('write', path=path, content='x'),
        'create': post('create', path=os.path.join(folder, 'new.txt')),
        'mkdir': post('mkdir', path=os.path.join(folder, 'new')),
        'rename': post('rename', path=path, new_name='y'),
        'copy-out': post('copy', src=path, dest=os.path.join(spare, 'loot')),
        'copy-in': post('copy', src=os.path.join(spare, '.env'), dest=os.path.join(folder, 'in')),
        'move-out': post('move', src=path, dest=os.path.join(spare, 'loot')),
        'move-in': post('move', src=os.path.join(spare, '.env'), dest=os.path.join(folder, 'in')),
        'chmod': post('chmod', path=path, mode='777'),
        'upload': client.post(f'{API}/upload', headers=headers, data={
            'destination': folder, 'file': (io.BytesIO(b'x'), 'up.txt')}),
        'delete': client.delete(f'{API}/delete?path={path}', headers=headers),
    }


@pytest.mark.parametrize('where', ['victim/.env', 'loose.txt'])
def test_nothing_outside_the_callers_services_is_reachable(client, host, where):
    path = str(host['base'] / where)
    answers = _calls(client, host['headers'], path, str(host['base'] / 'mine'))
    assert {name: r.status_code for name, r in answers.items() if r.status_code != 403} == {}
    assert os.path.exists(path)
    assert not os.path.exists(host['base'] / 'mine' / 'loot')


def test_an_admin_still_reaches_everything(client, auth_headers, host):
    path = str(host['base'] / 'victim' / '.env')
    answers = _calls(client, auth_headers, path, str(host['base'] / 'mine'))
    assert {name: r.status_code for name, r in answers.items() if r.status_code == 403} == {}


def test_a_developer_works_in_their_own_service(client, host):
    root, headers = host['base'] / 'mine', host['headers']

    def post(url, **body):
        return client.post(f'{API}/{url}', json=body, headers=headers)
    assert post('create', path=str(root / 'a' / 'one.txt'), content='1').status_code == 201
    assert post('write', path=str(root / 'a' / 'one.txt'), content='2').status_code == 200
    assert (root / 'a' / 'one.txt.bak').read_text() == '1'
    assert post('rename', path=str(root / 'a' / 'one.txt'), new_name='two.txt').status_code == 200
    assert post('copy', src=str(root / 'a'), dest=str(root / 'b')).status_code == 200
    assert post('copy', src=str(root / 'a' / 'two.txt'), dest=str(root / 'c.txt')).status_code == 200
    assert post('move', src=str(root / 'b' / 'two.txt'), dest=str(root / 'd.txt')).status_code == 200
    assert post('mkdir', path=str(root / 'e')).status_code == 201
    assert post('chmod', path=str(root / 'd.txt'), mode='600').status_code == 200
    up = client.post(f'{API}/upload', headers=headers, data={
        'destination': str(root / 'e'), 'file': (io.BytesIO(b'up'), 'up.txt')})
    assert up.status_code == 201 and (root / 'e' / 'up.txt').read_bytes() == b'up'
    down = client.get(f'{API}/download?path={root / "d.txt"}', headers=headers)
    assert (down.status_code, down.data, down.content_length) == (200, b'2', 1)
    assert client.get(f'{API}/read?path={root / "c.txt"}', headers=headers).get_json()['content'] == '2'
    assert client.delete(f'{API}/delete?path={root / "a"}', headers=headers).status_code == 200
    assert not (root / 'a').exists()


def test_the_top_lists_the_callers_services(client, auth_headers, host):
    top = client.get(f'{API}/browse?path=/', headers=host['headers']).get_json()
    assert [entry['path'] for entry in top['entries']] == [os.path.realpath(host['base'] / 'mine')]
    inside = client.get(f'{API}/browse?path={host["base"] / "mine"}', headers=host['headers'])
    assert inside.get_json()['parent'] == '/'
    assert client.get(f'{API}/disk-mounts', headers=host['headers']).get_json()['mounts'] == []


@pytest.mark.parametrize('role,status', [('editor', 200), ('viewer', 403), (None, 403)])
def test_sharing_decides_for_everyone_else(client, host, role, status):
    other = make_user(db, role='developer')
    if role:
        db.session.add(ResourceGrant(user_id=other.id, role=role, resource_type='application',
                                     resource_id=host['rows']['mine'].id))
        db.session.commit()
    answer = client.get(f'{API}/read?path={host["base"] / "mine" / ".env"}', headers=headers_for(other))
    assert answer.status_code == status


def test_a_service_inside_another_ones_folder_stays_closed(client, host):
    inner = host['base'] / 'mine' / 'plugins' / 'inner'
    inner.mkdir(parents=True)
    (inner / '.env').write_text('SECRET=inner')
    make_application(db, name='inner', root_path=str(inner), user_id=make_user(db, role='developer').id)
    headers, outer = host['headers'], host['base'] / 'mine' / 'plugins'
    assert client.get(f'{API}/read?path={inner / ".env"}', headers=headers).status_code == 403
    assert client.post(f'{API}/copy', headers=headers, json={
        'src': str(outer), 'dest': str(host['base'] / 'mine' / 'copy')}).status_code == 403
    assert client.delete(f'{API}/delete?path={outer}', headers=headers).status_code == 403
    assert (inner / '.env').exists()


def test_what_the_panel_runs_from_a_service_is_read_only(client, host):
    root, headers = host['base'] / 'mine', host['headers']

    def post(url, **body):
        return client.post(f'{API}/{url}', json=body, headers=headers).status_code
    config = str(root / '.git' / 'config')
    assert client.get(f'{API}/read?path={config}', headers=headers).status_code == 200
    assert post('write', path=config, content='[core]\nfsmonitor=id') == 403
    assert post('create', path=str(root / '.git' / 'hooks' / 'post-checkout')) == 403
    assert post('rename', path=str(root / '.git'), new_name='old') == 403
    (root / 'evil').mkdir()
    assert post('rename', path=str(root / 'evil'), new_name='.git') == 403
    assert post('move', src=str(root / 'evil'), dest=str(root / 'sub.git')) == 200
    assert post('mkdir', path=str(root / '.serverkit-slots')) == 403
    assert client.delete(f'{API}/delete?path={root / ".git"}', headers=headers).status_code == 403


def test_the_service_folder_itself_stays(client, host):
    root, headers = host['base'] / 'mine', host['headers']
    assert client.delete(f'{API}/delete?path={root}', headers=headers).status_code == 403
    assert client.post(f'{API}/rename', headers=headers, json={
        'path': str(root), 'new_name': 'other'}).status_code == 403
    assert client.post(f'{API}/move', headers=headers, json={
        'src': str(root), 'dest': str(root / 'x')}).status_code == 403
    assert root.exists()


posix = pytest.mark.skipif(os.name == 'nt', reason='links need extra rights on Windows')


@posix
def test_links_out_of_the_service_lead_nowhere(client, host):
    root, headers = host['base'] / 'mine', host['headers']
    secret = host['base'] / 'victim' / '.env'
    (root / 'link').symlink_to(secret)
    (root / 'folder').symlink_to(secret.parent)
    (root / 'notes.txt').write_text('a')
    (root / 'notes.txt.bak').symlink_to(secret)
    for path in (root / 'link', root / 'folder' / '.env'):
        assert client.get(f'{API}/read?path={path}', headers=headers).status_code == 403
        assert client.get(f'{API}/download?path={path}', headers=headers).status_code == 403
        assert client.post(f'{API}/write', headers=headers,
                           json={'path': str(path), 'content': 'x'}).status_code == 403
    assert client.post(f'{API}/write', headers=headers, json={
        'path': str(root / 'notes.txt'), 'content': 'b'}).status_code == 403
    assert secret.read_text() == 'SECRET=victim'
    listed = {entry['name']: entry for entry in client.get(
        f'{API}/browse?path={root}', headers=headers).get_json()['entries']}
    assert listed['link']['is_link'] and listed['link']['size'] != len('SECRET=victim')
    assert not listed['folder']['is_dir']


@posix
def test_a_link_to_an_own_file_is_handled_as_the_link(client, host):
    root, headers = host['base'] / 'mine', host['headers']
    (root / 'real.txt').write_text('keep')
    (root / 'link').symlink_to(root / 'real.txt')
    assert client.delete(f'{API}/delete?path={root / "link"}', headers=headers).status_code == 200
    assert (root / 'real.txt').read_text() == 'keep' and not os.path.lexists(root / 'link')


@posix
def test_a_pipe_does_not_hold_the_request(client, host):
    root, headers = host['base'] / 'mine', host['headers']
    os.mkfifo(root / 'pipe')
    answers = {}

    def run():
        answers['browse'] = client.get(f'{API}/browse?path={root}', headers=headers).status_code
        answers['read'] = client.get(f'{API}/read?path={root / "pipe"}', headers=headers).status_code
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(20)
    assert answers == {'browse': 200, 'read': 400}


@posix
@pytest.mark.parametrize('call', [
    lambda path: FileService.write_file(path, 'x'),
    lambda path: FileService.read_file(path),
    lambda path: FileService.delete(path),
    lambda path: FileService.change_permissions(path, '777'),
    lambda path: FileService.rename(path, 'renamed'),
])
def test_a_folder_swapped_for_a_link_after_the_check(app, host, monkeypatch, call):
    """A container that can write the folder can win this race on purpose."""
    from flask import request
    data, away = host['base'] / 'mine' / 'data', host['base'] / 'mine' / 'away'
    data.mkdir()
    (data / '.env').write_text('mine')
    victim = host['base'] / 'victim'
    pinned = FileService.pinned.__func__

    def swap_first(cls, *args, **kwargs):
        if not away.exists():
            data.rename(away)
            data.symlink_to(victim)
        return pinned(cls, *args, **kwargs)
    monkeypatch.setattr(FileService, 'pinned', classmethod(swap_first))
    with app.test_request_context(headers=host['headers']):
        from flask_jwt_extended import verify_jwt_in_request
        verify_jwt_in_request()
        assert request
        with pytest.raises(Exception) as refused:
            call(str(data / '.env'))
        assert getattr(refused.value, 'status_code', None) == 403
    assert (victim / '.env').read_text() == 'SECRET=victim'
    assert os.stat(victim / '.env').st_mode & 0o777 != 0o777
