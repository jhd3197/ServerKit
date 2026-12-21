"""File recovery for the wp-content directories a promotion actually changes."""
import os
import tarfile
import tempfile
from pathlib import Path

from app.services.backup_artifacts import require_readable_archive
from app.services.db_sync_service import DatabaseSyncService


_DIRECTORIES = {
    'plugins': 'include_plugins',
    'themes': 'include_themes',
    'mu-plugins': 'include_mu_plugins',
    'uploads': 'include_uploads',
}


def selected_paths(source_root, config):
    return [
        f'wp-content/{name}/' for name, key in _DIRECTORIES.items()
        if config.get(key, name != 'uploads')
        and (Path(source_root) / 'wp-content' / name).is_dir()
    ]


def archive_path(job):
    # Derive the path from the persisted job, never a caller-supplied filename.
    stamp = job.started_at.strftime('%Y%m%d%H%M%S%f')
    return Path(DatabaseSyncService.SNAPSHOT_DIR) / f'promotion-{job.id}-{stamp}.tar.gz'


def capture_files(job, root, paths):
    """Finish and verify the file snapshot before the first rsync --delete."""
    archive = archive_path(job)
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=archive.parent) as staging:
        candidate = Path(staging) / archive.name
        with tarfile.open(candidate, 'w:gz') as tar:
            for relative in paths:
                target = Path(root) / relative
                if target.is_symlink():
                    raise ValueError(f'Cannot back up linked directory {relative}.')
                if target.exists():
                    if not target.is_dir():
                        raise ValueError(f'Expected a directory at {relative}.')
                    tar.add(target, arcname=relative)
                else:
                    # Restoring an empty directory removes newly introduced files.
                    empty = tarfile.TarInfo(relative)
                    empty.type = tarfile.DIRTYPE
                    empty.mode = 0o755
                    tar.addfile(empty)
        require_readable_archive(candidate)
        if os.name != 'nt':
            os.chmod(candidate, 0o600)
        os.replace(candidate, archive)


def restore_files(job, root, sync_directory):
    """Stage the entire archive before touching the target. Leave other paths alone."""
    archive = archive_path(job)
    require_readable_archive(archive)
    with tempfile.TemporaryDirectory(dir=archive.parent) as staging:
        with tarfile.open(archive, 'r:gz') as tar:
            tar.extractall(staging, filter='data')
        paths = [f'wp-content/{name}/' for name in _DIRECTORIES
                 if (Path(staging) / 'wp-content' / name).is_dir()]
        if not paths:
            raise ValueError('No code directories found in the pre-promotion archive.')
        for relative in paths:
            if (Path(root) / relative).is_symlink():
                raise ValueError(f'Cannot restore linked directory {relative}.')
        for relative in paths:
            result = sync_directory(os.path.join(staging, relative), os.path.join(root, relative))
            if not result.get('success'):
                raise ValueError(f"Code rollback failed for {relative}: {result.get('error')}")
    return paths
