"""Adjust a plain ``pg_dump`` file while it is fed to ``psql``.

A restore stops at the first error, and two things a healthy dump contains can
fail without anything being wrong with the data:

- ``SET transaction_timeout``, written by pg_dump 17 and newer, is unknown to
  PostgreSQL 16 and older.
- ``DROP EXTENSION`` and ``COMMENT ON EXTENSION`` need the extension's owner.
  An extension installed by a superuser isn't owned by the app's user.

Only these statements change, and only the one error each is known for is
tolerated. Everything else still stops the restore.
"""
import re
import shutil

_ENTRY = re.compile(rb'-- Name: .*; Type: ([A-Z ]+); Schema: ')
# What pg_dump writes before the first type, function or table. The scan ends
# at any other entry, so function bodies and COPY data are never looked at.
_LEADING_TYPES = {b'SCHEMA', b'PROCEDURAL LANGUAGE', b'COLLATION', b'EXTENSION',
                  b'COMMENT', b'ACL'}
_TIMEOUT = b'SET transaction_timeout = 0;'
# The same setting, applied only where the server has it.
_TIMEOUT_IF_KNOWN = (
    b"SELECT pg_catalog.set_config(name, '0', false) FROM pg_catalog.pg_settings "
    b"WHERE name = 'transaction_timeout';\n"
)
_OWNER_ONLY = (b'DROP EXTENSION IF EXISTS ', b'COMMENT ON EXTENSION ')


def _unless_not_owner(statement: bytes) -> bytes:
    """Run *statement*, skipping it if this user doesn't own the extension."""
    tag = b'$serverkit$'
    while tag in statement:
        tag = tag[:-1] + b'_$'
    return (b'DO ' + tag + b' BEGIN ' + statement.strip()
            + b' EXCEPTION WHEN insufficient_privilege THEN NULL; END ' + tag + b';\n')


def copy_for_restore(source, target, chunk: int = 1024 * 1024) -> None:
    """Copy the dump in *source* to *target*, adjusting the statements above."""
    for line in source:
        entry = _ENTRY.match(line)
        if entry and entry.group(1) not in _LEADING_TYPES:
            target.write(line)
            break
        if line.rstrip() == _TIMEOUT:
            line = _TIMEOUT_IF_KNOWN
        elif line.startswith(_OWNER_ONLY):
            # A comment can span lines: it ends at a ';' outside the quotes.
            while line.count(b"'") % 2 or not line.rstrip().endswith(b';'):
                more = source.readline()
                if not more:
                    break
                line += more
            line = _unless_not_owner(line)
        target.write(line)
    shutil.copyfileobj(source, target, chunk)
