"""The statements a PostgreSQL restore adjusts, and the ones it must not."""
import io

from app.utils.postgres_dump import copy_for_restore


def _copied(sql):
    target = io.BytesIO()
    copy_for_restore(io.BytesIO(sql), target, 16)
    return target.getvalue()


HEAD = b'SET lock_timeout = 0;\n'
TABLE = b'--\n-- Name: notes; Type: TABLE; Schema: public; Owner: app\n--\n\n'


def test_transaction_timeout_is_set_only_where_the_server_knows_it():
    out = _copied(HEAD + b'SET transaction_timeout = 0;\n' + TABLE)
    assert b'SET transaction_timeout' not in out
    assert b"WHERE name = 'transaction_timeout';\n" in out
    assert out.startswith(HEAD) and out.endswith(TABLE)


def test_extension_statements_tolerate_only_a_missing_ownership():
    create = b'CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;\n'
    out = _copied(
        b'DROP TABLE IF EXISTS public.notes;\nDROP EXTENSION IF EXISTS pgcrypto;\n'
        b'-- Name: pgcrypto; Type: EXTENSION; Schema: -; Owner: -\n' + create
        + b'-- Name: EXTENSION pgcrypto; Type: COMMENT; Schema: -; Owner: \n'
        + b"COMMENT ON EXTENSION pgcrypto IS 'it''s;\ntwo $serverkit$ lines';\n" + TABLE)
    guard = b' EXCEPTION WHEN insufficient_privilege THEN NULL; END '
    assert out.count(guard) == 2
    assert b'BEGIN DROP EXTENSION IF EXISTS pgcrypto;' + guard in out
    assert (b"DO $serverkit_$ BEGIN COMMENT ON EXTENSION pgcrypto IS 'it''s;\n"
            b"two $serverkit$ lines';" + guard + b'$serverkit_$;\n') in out
    # Anything else keeps failing out loud.
    assert b'\nDROP TABLE' in b'\n' + out and create in out


def test_everything_from_the_first_table_on_is_untouched():
    data = TABLE + (
        b'COPY public.notes (body) FROM stdin;\n'
        b'SET transaction_timeout = 0;\nDROP EXTENSION IF EXISTS pgcrypto;\n'
        b"COMMENT ON EXTENSION pgcrypto IS 'x';\n\\.\n")
    assert _copied(HEAD + data) == HEAD + data


def test_a_dump_without_entries_or_a_final_newline_is_copied_whole():
    assert _copied(b'SELECT 1;\nSELECT 2;') == b'SELECT 1;\nSELECT 2;'
