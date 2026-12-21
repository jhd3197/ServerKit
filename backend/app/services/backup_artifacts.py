"""Read safety copies before allowing a restore or a promotion to overwrite data."""
import gzip
import os
import subprocess
import tarfile
import zlib
from contextlib import contextmanager


@contextmanager
def _readable_path(path):
    if not path or not os.path.isfile(path):
        raise ValueError('Backup file is missing.')
    path = os.fspath(path)
    temporary = None
    try:
        if path.endswith('.enc'):
            from app.services.backup_service import BackupService
            path, temporary = BackupService._resolve_for_restore(path)
        yield path
    except (OSError, EOFError, zlib.error, tarfile.TarError) as exc:
        raise ValueError(f'Backup file is unreadable: {exc}') from exc
    finally:
        if temporary and os.path.exists(temporary):
            os.remove(temporary)


def require_readable_dump(path, *, compressed=None):
    """Read through the gzip trailer so an empty or truncated dump cannot pass."""
    with _readable_path(path) as local:
        if compressed is None:
            compressed = os.fspath(path).removesuffix('.enc').endswith('.gz')
        reader = gzip.open if compressed else open
        with reader(local, 'rb') as stream:
            size = sum(len(block) for block in iter(lambda: stream.read(1024 * 1024), b''))
    if not size:
        raise ValueError('Backup file is empty.')
    return size


def require_readable_archive(path):
    """Check the tar structure and read the full compressed stream."""
    with _readable_path(path) as local:
        if local.endswith('.zst'):
            # The producer uses GNU tar and zstd, which Python 3.11 lacks.
            from app.utils.system import run_checked
            result = run_checked(['tar', '-tf', local], timeout=1800,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if not result['success']:
                raise ValueError('Backup archive is unreadable.')
            return
        reader = gzip.open if os.fspath(path).removesuffix('.enc').endswith('.gz') else open
        with reader(local, 'rb') as stream:
            with tarfile.open(fileobj=stream, mode='r|') as archive:
                if not sum(1 for _ in archive):
                    raise ValueError('Backup archive is empty.')
            # tar may stop at end-of-archive before gzip checks its trailer.
            while stream.read(1024 * 1024):
                pass


def require_safety_copy(target_type, storage_path, meta):
    primary = meta.get('primary_archive') or storage_path
    if meta.get('incremental') or meta.get('kind', 'full') != 'full':
        raise ValueError('Expected a full safety backup.')
    if target_type in ('application', 'files', 'wordpress_site'):
        require_readable_archive(primary)
        if target_type == 'wordpress_site':
            require_readable_dump(os.path.join(storage_path, 'database.sql'))
    else:
        # Third-party providers may supply opaque binary artifacts.
        require_readable_dump(primary, compressed=None if target_type == 'database' else False)
