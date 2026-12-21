"""Promotion and rollback exercise real history and temporary WordPress trees."""
import gzip
import shutil
import sqlite3
from unittest.mock import Mock

import pytest

from app import db
from app.models.application import Application
from app.models.promotion_job import PromotionJob
from app.models.wordpress_site import WordPressSite
from app.services import promotion_files
from app.services.db_sync_service import DatabaseSyncService as Sync
from app.services.environment_docker_service import EnvironmentDockerService
from app.services.environment_pipeline_service import EnvironmentPipelineService as Pipeline
from factories import make_user


@pytest.fixture
def sites(app, tmp_path, monkeypatch):
    user = make_user(db)
    sites = []
    for name in ('staging', 'production'):
        root = tmp_path / name
        plugins = root / 'wp-content' / 'plugins'
        plugins.mkdir(parents=True)
        (plugins / 'example.php').write_text(name)
        application = Application(name=name, app_type='wordpress', user_id=user.id, root_path=str(root))
        db.session.add(application)
        db.session.flush()
        site = WordPressSite(application_id=application.id, environment_type=name, db_name=name)
        db.session.add(site)
        sites.append(site)
    db.session.commit()
    monkeypatch.setattr(Sync, 'SNAPSHOT_DIR', str(tmp_path / 'snapshots'))
    for method in ('create_snapshot', 'export_from_container', 'upload_snapshot_offsite',
                   'clone_database', 'clone_between_containers', 'restore_snapshot', 'import_to_container'):
        monkeypatch.setattr(Sync, method, Mock(return_value={'success': True}))
    monkeypatch.setattr(EnvironmentDockerService, 'exec_in_container', Mock())
    monkeypatch.setattr(Pipeline, '_send_notification', Mock())
    monkeypatch.setattr(Pipeline, '_rsync_directory', Mock(return_value={'success': True}))
    return tuple(site.id for site in sites)


@pytest.mark.parametrize('invalid', ['failed', 'missing', 'truncated'])
def test_compose_database_failure_stops_before_clone(sites, monkeypatch, tmp_path, invalid):
    monkeypatch.setattr(Pipeline, '_get_compose_path', Mock(return_value=str(tmp_path / 'compose.yaml')))
    path = tmp_path / 'test.sql.gz'
    if invalid == 'truncated':
        path.write_bytes(gzip.compress(b'SELECT 1;')[:-1])
    Sync.export_from_container.return_value = {
        'success': invalid != 'failed', 'file_path': str(path), 'error': 'storage offline',
    }
    result = Pipeline.promote_database(*sites, config={'backup_target_first': True})
    assert not result['success']
    Sync.clone_between_containers.assert_not_called()
    assert PromotionJob.query.one().status == 'failed'
    assert not WordPressSite.query.filter_by(is_locked=True).count()


def test_full_promotion_backs_up_before_any_write(sites, tmp_path, monkeypatch):
    Sync.create_snapshot.return_value = {'success': False, 'error': 'storage offline'}
    result = Pipeline.promote_full(*sites)
    assert not result['success'] and 'storage offline' in result['error']
    Pipeline._rsync_directory.assert_not_called()
    Sync.clone_database.assert_not_called()

    path = tmp_path / 'db.sql.gz'
    path.write_bytes(gzip.compress(b'SELECT 1;'))
    Sync.create_snapshot.return_value = {'success': True, 'snapshot': {'file_path': str(path)}}
    monkeypatch.setattr(promotion_files, 'capture_files', Mock(side_effect=OSError('disk full')))
    result = Pipeline.promote_full(*sites)
    assert not result['success'] and 'disk full' in result['error']
    Pipeline._rsync_directory.assert_not_called()
    Sync.clone_database.assert_not_called()
    assert not WordPressSite.query.filter_by(is_locked=True).count()


def test_partial_promotion_has_separate_file_and_database_rollback(sites, tmp_path):
    def copy_directory(source, destination):
        shutil.copytree(source, destination, dirs_exist_ok=True)
        return {'success': True}

    path = tmp_path / 'db.sql.gz'
    path.write_bytes(gzip.compress(b'SELECT 1;'))
    Sync.create_snapshot.return_value = {'success': True, 'snapshot': {'file_path': str(path)}}
    Sync.clone_database.return_value = {'success': False, 'error': 'import interrupted'}
    Pipeline._rsync_directory.side_effect = copy_directory
    plugin = tmp_path / 'production' / 'wp-content' / 'plugins' / 'example.php'
    result = Pipeline.promote_full(*sites)
    assert not result['success'] and 'import interrupted' in result['error']
    assert plugin.read_text() == 'staging'
    Sync.create_snapshot.assert_called_once()
    code = PromotionJob.query.filter_by(promotion_type='code').one()
    data = PromotionJob.query.filter_by(promotion_type='database').one()
    assert code.pre_promotion_snapshot_id == data.pre_promotion_snapshot_id
    assert data.pre_promotion_snapshot_id is not None
    assert Pipeline.rollback_scope(code) == 'code'
    assert Pipeline.rollback_scope(data) == 'database'

    restored = Pipeline.rollback_promotion(code.id)
    assert restored['success'] and restored['rollback_scope'] == 'code'
    assert plugin.read_text() == 'production'
    assert Pipeline.rollback_scope(code) is None
    Sync.restore_snapshot.assert_not_called()
    restored = Pipeline.rollback_promotion(data.id)
    assert restored['success'] and restored['rollback_scope'] == 'database'
    Sync.restore_snapshot.assert_called_once()


def test_explicit_opt_out_does_not_offer_a_file_rollback(sites):
    result = Pipeline.promote_full(*sites, config={'backup_target_first': False})
    assert result['success']
    Sync.create_snapshot.assert_not_called()
    Sync.clone_database.assert_called_once()
    restored = Pipeline.rollback_promotion(result['code_result']['promotion_job']['id'])
    assert not restored['success'] and 'No code backup' in restored['error']
    Sync.restore_snapshot.assert_not_called()


def test_excluded_store_orders_survive_host_promotion(tmp_path, monkeypatch):
    """Model mysqldump's per-table replacement on a real, in-memory target."""
    monkeypatch.setattr(Sync, 'TEMP_DIR', str(tmp_path))
    monkeypatch.setattr(Sync, 'SNAPSHOT_DIR', str(tmp_path))
    sql = tmp_path / 'clone.sql'
    sql.write_text('DROP TABLE IF EXISTS wp_pages; CREATE TABLE wp_pages (id INT);'
                   'INSERT INTO wp_pages VALUES (8);')
    snapshot = Mock(return_value={'success': True, 'snapshot': {'file_path': str(sql)}})
    monkeypatch.setattr(Sync, 'create_snapshot', snapshot)
    drop = Mock(side_effect=AssertionError('must not drop a database with excluded tables'))
    monkeypatch.setattr(Sync, '_run_mysql', drop)
    target = sqlite3.connect(':memory:')
    target.executescript('CREATE TABLE wp_wc_orders (id INT); INSERT INTO wp_wc_orders VALUES (42);'
                         'CREATE TABLE wp_pages (id INT); INSERT INTO wp_pages VALUES (3);')

    def restore(file_path, **kwargs):
        target.executescript(sql.read_text())
        return {'success': True}

    monkeypatch.setattr(Sync, 'restore_snapshot', restore)
    result = Sync.clone_database('staging', 'live', options={'exclude_tables': ['wp_wc_orders']})
    assert result['success']
    assert snapshot.call_args.kwargs['exclude_tables'] == ['wp_wc_orders']
    drop.assert_not_called()
    assert target.execute('SELECT id FROM wp_wc_orders').fetchall() == [(42,)]
    assert target.execute('SELECT id FROM wp_pages').fetchall() == [(8,)]
    target.close()


def test_truncate_keeps_schema_without_requiring_prefix_remap(tmp_path):
    source, result = tmp_path / 'input.sql', tmp_path / 'out.sql'
    source.write_text('CREATE TABLE `store_logs` (id INT);\n'
                      'INSERT INTO `store_logs` VALUES (3);\n'
                      'INSERT INTO `store_products` VALUES (5);\n')
    assert Sync._transform_dump(source, result, {'truncate_tables': ['store_logs']})['success']
    assert result.read_text() == ('CREATE TABLE `store_logs` (id INT);\n'
                                  'INSERT INTO `store_products` VALUES (5);\n')
