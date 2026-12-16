"""Saving an already configured service's Git deployment (e.g. toggling
auto-deploy) must keep its webhook token and deploy history, or every webhook
URL registered with the Git provider silently stops working."""
from app.services.git_service import GitService


def _store(monkeypatch, initial):
    store = {'config': initial}
    monkeypatch.setattr(GitService, 'get_config', classmethod(lambda cls: store['config']))

    def save(cls, config):
        store['config'] = config
        return {'success': True}

    monkeypatch.setattr(GitService, 'save_config', classmethod(save))
    return store


def test_a_new_connection_gets_a_token(monkeypatch):
    store = _store(monkeypatch, {'apps': {}})
    result = GitService.configure_deployment(7, '/srv/app', 'https://github.com/o/r.git', 'main', auto_deploy=False)
    token = store['config']['apps']['7']['webhook_token']
    assert token and len(token) == 16
    assert result['webhook_url'] == f'/api/v1/deploy/webhook/7/{token}'
    assert store['config']['apps']['7']['deploy_count'] == 0


def test_saving_again_keeps_the_token_and_history(monkeypatch):
    store = _store(monkeypatch, {'apps': {'7': {
        'app_id': 7, 'app_path': '/srv/app', 'repo_url': 'https://github.com/o/r.git', 'branch': 'main',
        'auto_deploy': False, 'pre_deploy_script': None, 'post_deploy_script': None,
        'webhook_token': 'keepthistoken123', 'created_at': '2026-12-10T10:00:00',
        'last_deploy': '2026-12-13T09:00:00', 'deploy_count': 4,
    }}})
    result = GitService.configure_deployment(7, '/srv/app', 'https://github.com/o/r.git', 'main', auto_deploy=True)
    saved = store['config']['apps']['7']
    assert saved['auto_deploy'] is True
    assert saved['webhook_token'] == 'keepthistoken123'
    assert result['webhook_url'] == '/api/v1/deploy/webhook/7/keepthistoken123'
    assert (saved['created_at'], saved['last_deploy'], saved['deploy_count']) == ('2026-12-10T10:00:00', '2026-12-13T09:00:00', 4)


def test_reconnecting_after_disconnect_gets_a_new_token(monkeypatch):
    store = _store(monkeypatch, {'apps': {'7': {'webhook_token': 'oldtoken12345678'}}})
    assert GitService.remove_deployment(7)['success']
    GitService.configure_deployment(7, '/srv/app', 'https://github.com/o/r.git')
    assert store['config']['apps']['7']['webhook_token'] != 'oldtoken12345678'
