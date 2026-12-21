"""Tier-1 backup verification.

Every ``backup.policy.run`` writes a ``manifest.json`` next to its archives and
then runs a cheap, always-on verification pass over the produced archive(s):

  * **manifest** (:func:`write_manifest`) — file list, per-artifact sha256,
    sizes, chain refs; the sha256 of the *primary* archive is denormalized onto
    the :class:`BackupRun` row (``checksum_sha256``) so later offsite checks can
    compare against a STORED hash rather than one recomputed from the same
    possibly-corrupt local file (Decision 3).
  * **verifier** (:func:`verify_run_tier1`) — a full ``tar -t`` style listing
    (readability) plus a sha256 spot-check of the primary archive against the
    stored value, promoting the run up the ladder
    ``none → listed → hashed``. Only a real restore drill ever reaches
    ``drilled``.

Everything here is cross-platform: the listing falls back to Python's
``tarfile`` where GNU ``tar`` is unavailable (e.g. Windows dev), and the hash is
computed in Python.
"""
import hashlib
import json
import logging
import os
from datetime import datetime

logger = logging.getLogger(__name__)

# Bump when the manifest shape changes in a backward-incompatible way.
MANIFEST_VERSION = 1
MANIFEST_NAME = 'manifest.json'

_HASH_CHUNK = 1 << 20  # 1 MiB


# --------------------------------------------------------------------------- #
# Hashing helpers
# --------------------------------------------------------------------------- #

def sha256_file(path):
    """Return the hex sha256 of a file, or ``None`` if it is missing/unreadable."""
    if not path or not os.path.isfile(path):
        return None
    digest = hashlib.sha256()
    try:
        with open(path, 'rb') as fh:
            for chunk in iter(lambda: fh.read(_HASH_CHUNK), b''):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _base_dir(run, meta):
    """Directory that holds a run's artifacts (where manifest.json lives)."""
    primary = meta.get('primary_archive')
    if primary:
        return os.path.dirname(primary) or (run.storage_path or '.')
    sp = run.storage_path
    if sp and os.path.isdir(sp):
        return sp
    if sp:
        return os.path.dirname(sp) or '.'
    return '.'


def _manifest_path(run, meta):
    # Database and file backups live beside other runs in shared directories.
    # Never hash every sibling or overwrite another backup's manifest.
    if run.storage_path and not os.path.isdir(run.storage_path):
        return os.fspath(run.storage_path) + '.manifest.json'
    return os.path.join(_base_dir(run, meta), MANIFEST_NAME)


# --------------------------------------------------------------------------- #
# Manifest writer
# --------------------------------------------------------------------------- #

def write_manifest(run, meta):
    """Write ``manifest.json`` next to a run's archives and denormalize the
    primary archive's sha256 onto the run row.

    Returns the manifest dict. Does NOT commit — the caller owns the session.
    """
    base = _base_dir(run, meta)
    primary = meta.get('primary_archive')
    primary_name = os.path.basename(primary) if primary else None

    artifacts = []
    if run.storage_path and os.path.isdir(run.storage_path) and os.path.isdir(base):
        for entry in sorted(os.listdir(base)):
            if entry == MANIFEST_NAME:
                continue
            full = os.path.join(base, entry)
            if not os.path.isfile(full):
                continue
            artifacts.append({
                'name': entry,
                'size': os.path.getsize(full),
                'sha256': sha256_file(full),
            })
    elif primary and os.path.isfile(primary):
        # storage_path is a single file (e.g. a database dump).
        artifacts.append({
            'name': primary_name,
            'size': os.path.getsize(primary),
            'sha256': sha256_file(primary),
        })

    primary_sha256 = None
    for art in artifacts:
        if art['name'] == primary_name:
            primary_sha256 = art['sha256']
            break
    if primary_sha256 is None and primary and os.path.isfile(primary):
        primary_sha256 = sha256_file(primary)

    manifest = {
        'version': MANIFEST_VERSION,
        'run_id': run.id,
        'kind': meta.get('kind') or run.kind,
        'engine': meta.get('engine'),
        'created_at': datetime.utcnow().isoformat() + 'Z',
        'primary_archive': primary_name,
        'primary_sha256': primary_sha256,
        'artifacts': artifacts,
        'totals': {
            'count': len(artifacts),
            'bytes': sum(a['size'] for a in artifacts),
        },
        'chain': {
            'incremental': bool(meta.get('incremental')),
            'full_run_id': meta.get('full_run_id'),
        },
        'tool_versions': _tool_versions(),
    }

    # Denormalize the primary hash onto the run (Decision 3).
    if primary_sha256:
        run.checksum_sha256 = primary_sha256

    if run.storage_path and os.path.isdir(base):
        try:
            with open(_manifest_path(run, meta), 'w', encoding='utf-8') as fh:
                json.dump(manifest, fh, indent=2)
        except OSError as exc:  # best-effort — the row still carries the hash
            logger.warning('could not write manifest for run %s: %s', run.id, exc)

    return manifest


def read_manifest(run, meta=None):
    """Load a run's on-disk manifest, or ``None`` if absent/unreadable."""
    meta = meta if meta is not None else (run.get_metadata() or {})
    path = _manifest_path(run, meta)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _tool_versions():
    versions = {'python_tarfile': True}
    try:
        from app.utils.system import is_command_available
        versions['gnu_tar'] = bool(is_command_available('tar'))
    except Exception:  # noqa: BLE001
        pass
    return versions


# --------------------------------------------------------------------------- #
# Post-run verifier (Tier 1)
# --------------------------------------------------------------------------- #

def _list_archive(path, engine):
    """Check the real format, including compressed or encrypted dumps."""
    from app.services.backup_artifacts import require_readable_archive, require_readable_dump
    try:
        if engine == 'database':
            require_readable_dump(path)
        else:
            require_readable_archive(path)
        return True, None
    except Exception as exc:  # noqa: BLE001 — any read failure means unreadable
        return False, str(exc)


def _stored_sha256(run, meta):
    if getattr(run, 'checksum_sha256', None):
        return run.checksum_sha256
    manifest = read_manifest(run, meta)
    if manifest and manifest.get('primary_sha256'):
        return manifest['primary_sha256']
    return (meta or {}).get('primary_sha256')


def verify_run_tier1(run, meta):
    """Verify a freshly produced run and set its verify ladder position.

    Ladder: ``none`` (archive unreadable) → ``listed`` (readable but checksum
    unverified/mismatch) → ``hashed`` (checksum matches the stored manifest).

    Mutates ``run.verify_level`` / ``run.verify_error`` / ``run.verified_at``
    (does NOT commit) and returns a probes dict.
    """
    primary = meta.get('primary_archive')
    probes = {'listed': [], 'hashed': False, 'sha256': None}
    run.verified_at = datetime.utcnow()

    if not primary or not os.path.exists(primary):
        run.verify_level = 'none'
        run.verify_error = 'Primary archive not found on disk (not readable).'
        probes['listed'].append({'name': os.path.basename(primary) if primary else None,
                                  'ok': False, 'error': 'missing'})
        return probes

    ok, err = _list_archive(primary, meta.get('engine'))
    probes['listed'].append({
        'name': os.path.basename(primary), 'ok': ok,
        'error': err,
    })
    if ok and meta.get('engine') == 'wordpress_site' and 'database' in (meta.get('includes') or []):
        ok, err = _list_archive(os.path.join(run.storage_path, 'database.sql'), 'database')
        probes['listed'].append({'name': 'database.sql', 'ok': ok, 'error': err})
    if not ok:
        run.verify_level = 'none'
        run.verify_error = f'Backup archive is not readable: {(err or "")[:200]}'
        return probes

    stored = _stored_sha256(run, meta)
    actual = sha256_file(primary)
    probes['sha256'] = actual

    if stored and actual and actual == stored:
        run.verify_level = 'hashed'
        run.verify_error = None
        probes['hashed'] = True
    else:
        run.verify_level = 'listed'
        probes['hashed'] = False
        if stored and actual and actual != stored:
            run.verify_error = (f'Checksum mismatch: expected {stored[:12]}…, '
                                f'got {actual[:12]}…')
        else:
            run.verify_error = 'No stored checksum available to compare against.'
    return probes
