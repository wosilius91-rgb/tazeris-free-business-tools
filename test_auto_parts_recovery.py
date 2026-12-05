"""Encrypted backup safety and actual restore into disposable localhost databases."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlparse
import uuid

import auto_parts_recovery as recovery


class RecoveryFiles(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="autovalta-recovery-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.key_file = self.root / "keys" / "backup.key"
        recovery.generate_key(self.key_file)
        self.key = recovery._key(self.key_file)
        self.archive = self.root / "sample.enc"

    def encrypted(self, plain=None):
        # Synthetic bytes exercise authenticated streaming, not PostgreSQL validity.
        plain = plain or b"PGDMP" + b"synthetic-private-fixture-" * 100000
        with self.archive.open("wb") as target:
            recovery._encrypt(BytesIO(plain), target, self.key)
        self.archive.chmod(0o600)
        return plain

    def test_roundtrip_stream_and_authentication_failures(self):
        plain = self.encrypted()
        encrypted = self.archive.read_bytes()
        self.assertNotIn(b"synthetic-private-fixture", encrypted)
        output = BytesIO()
        with recovery._private_file(self.archive) as source:
            meta = recovery._decrypt(source, self.key, output)
        self.assertEqual(output.read(), plain)
        self.assertEqual(meta["encrypted_bytes"], len(encrypted))
        self.assertTrue(recovery.verify(self.archive, self.key_file)["ok"])
        for damaged in (encrypted[:-1], encrypted[:recovery.HEADER_SIZE + 10],
                        encrypted[:60] + bytes([encrypted[60] ^ 1]) + encrypted[61:]):
            self.archive.write_bytes(damaged)
            with self.assertRaises(recovery.RecoveryError):
                recovery.verify(self.archive, self.key_file)
        self.archive.write_bytes(encrypted)
        with self.archive.open("rb") as source, self.assertRaises(recovery.RecoveryError):
            recovery._decrypt(source, os.urandom(32))

    def test_key_and_directory_permissions_and_key_no_overwrite(self):
        original = self.key_file.read_bytes()
        with self.assertRaises(recovery.RecoveryError):
            recovery.generate_key(self.key_file)
        self.assertEqual(self.key_file.read_bytes(), original)
        with self.assertRaises(recovery.RecoveryError):
            recovery._key(self.key_file, self.key_file.parent)
        self.key_file.chmod(0o644)
        with self.assertRaises(recovery.RecoveryError):
            recovery._key(self.key_file)
        self.key_file.chmod(0o600)
        link = self.root / "linked.key"
        link.symlink_to(self.key_file)
        with self.assertRaises(recovery.RecoveryError):
            recovery._key(link)
        fifo = self.root / "not-a-regular-file"
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(recovery.RecoveryError):
            recovery._key(fifo)
        self.root.chmod(0o755)
        with self.assertRaises(recovery.RecoveryError):
            recovery._private_directory(self.root)
        self.root.chmod(0o700)

    def test_restore_never_connects_before_full_authentication(self):
        self.encrypted()
        damaged = bytearray(self.archive.read_bytes())
        damaged[-1] ^= 1
        self.archive.write_bytes(damaged)
        with patch.object(recovery, "_pg_environment", return_value={}), \
             patch.object(recovery, "_binary", return_value="pg_restore"), \
             patch.object(recovery, "_check_destination") as connect, \
             patch.object(recovery, "_process") as execute:
            with self.assertRaises(recovery.RecoveryError):
                recovery.restore(self.archive, self.key_file, "synthetic", "synthetic")
            connect.assert_not_called()
            execute.assert_not_called()

    def test_failure_retains_last_good_receipt_and_private_status(self):
        directory = recovery._private_directory(self.root / "archives")
        name = "autovalta-20261205T020304000000Z-123456abcdef.pgdump.enc"
        archive = directory / name
        archive.write_bytes(b"synthetic existing archive")
        archive.chmod(0o600)
        last = {"file": name, "created_at": datetime.now(timezone.utc).isoformat(), "bytes": archive.stat().st_size}
        recovery._record(directory, last)
        state = recovery.status(directory)
        self.assertEqual(state["state"], "recent")
        self.assertTrue(state["healthy"])
        self.assertNotIn("file", state)
        self.assertNotIn(str(directory), json.dumps(state))
        recovery._record(directory)
        self.assertEqual(recovery.status(directory)["state"], "failed")
        last["created_at"] = (datetime.now(timezone.utc) - timedelta(hours=27)).isoformat()
        recovery._record(directory, last)
        self.assertEqual(recovery.status(directory)["state"], "stale")
        # A partial/corrupt receipt must fail closed instead of escaping from
        # the status interface or suggesting the destination is unconfigured.
        del last["created_at"]
        recovery._record(directory, last)
        self.assertEqual(recovery.status(directory)["state"], "unverified")
        archive.unlink()
        self.assertEqual(recovery.status(directory)["state"], "unverified")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(recovery.status()["state"], "not_configured")
        missing = self.root / "must-not-be-created"
        self.assertEqual(recovery.status(missing)["state"], "unverified")
        self.assertFalse(missing.exists())

    def test_cli_errors_never_print_database_credentials(self):
        capture = StringIO()
        with patch.object(recovery, "backup", side_effect=RuntimeError("postgres://secret:private@host/database")), \
             redirect_stderr(capture):
            self.assertEqual(recovery.main(["backup"]), 1)
        self.assertNotIn("secret", capture.getvalue())
        self.assertNotIn("private@", capture.getvalue())
        with patch.dict(os.environ, {}, clear=True), redirect_stdout(StringIO()):
            self.assertEqual(recovery.main(["status"]), 1)

    def test_pg_connection_values_are_not_command_arguments_or_inherited(self):
        with patch.dict(os.environ, {"PGPASSWORD": "wrong-secret", "PGHOST": "wrong-host"}):
            env = recovery._pg_environment("postgresql://fixture:fixture-private@127.0.0.1:5432/fixture?sslmode=disable")
        self.assertEqual(env["PGPASSWORD"], "fixture-private")
        self.assertEqual(env["PGHOST"], "127.0.0.1")
        self.assertEqual(env["PGDATABASE"], "fixture")
        self.assertEqual(env["PGSSLMODE"], "disable")
        with self.assertRaises(recovery.RecoveryError):
            recovery._pg_environment(None)


def _pg_tools_available():
    try:
        return bool(recovery._binary("pg_dump") and recovery._binary("pg_restore"))
    except recovery.RecoveryError:
        return False


@unittest.skipUnless(os.environ.get("AUTO_PARTS_TEST_DATABASE_URL") and _pg_tools_available(),
                     "isolated PostgreSQL and matching pg_dump/pg_restore required")
class RecoveryPostgres(unittest.TestCase):
    def test_partial_restore_connection_cannot_validate_an_inherited_database(self):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        configured = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed = urlparse(configured)
        self.assertIn(parsed.hostname, ("localhost", "127.0.0.1"))
        self.assertEqual(parsed.path, "/auto_parts_test")
        parameters = conninfo_to_dict(configured)
        suffix = uuid.uuid4().hex[:12]
        source_name = "autovalta_env_source_" + suffix
        target_name = "autovalta_env_target_" + suffix
        # libpq's default database name is the role name. Give this temporary
        # role its own nonempty default DB so the old bug cannot affect any
        # unrelated database in the test cluster, even if it regresses.
        role = "autovalta_env_default_" + suffix
        password = uuid.uuid4().hex
        source_url = make_conninfo(**{**parameters, "dbname": source_name})
        restore_parameters = {**parameters, "user": role, "password": password}
        restore_parameters.pop("dbname")
        partial_url = make_conninfo(**restore_parameters)
        target_url = make_conninfo(**restore_parameters, dbname=target_name)
        default_url = make_conninfo(**restore_parameters, dbname=role)
        created = []
        with psycopg.connect(configured, autocommit=True) as administration:
            administration.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)))
            try:
                for name in (source_name, target_name, role):
                    administration.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(
                        sql.Identifier(name), sql.Identifier(role)))
                    created.append(name)
                with psycopg.connect(source_url) as conn:
                    conn.execute("CREATE TABLE synthetic_restored_payload (id integer PRIMARY KEY)")
                    conn.execute("INSERT INTO synthetic_restored_payload VALUES (42)")
                with psycopg.connect(default_url) as conn:
                    conn.execute("CREATE TABLE synthetic_existing_guard (id integer PRIMARY KEY)")
                    conn.execute("INSERT INTO synthetic_existing_guard VALUES (99)")
                with tempfile.TemporaryDirectory(prefix="autovalta-recovery-env-test-") as temp:
                    root = Path(temp)
                    key_file = root / "keys" / "key"
                    recovery.generate_key(key_file)
                    saved = recovery.backup(root / "archives", key_file, source_url)
                    archive = root / "archives" / saved["file"]
                    with patch.dict(os.environ, {"PGDATABASE": target_name}):
                        with self.assertRaisesRegex(recovery.RecoveryError, "nesutampa"):
                            recovery.restore(archive, key_file, partial_url, target_name)
                        with self.assertRaisesRegex(recovery.RecoveryError, "nėra tuščia"):
                            recovery.restore(archive, key_file, partial_url, role)
                    with psycopg.connect(default_url) as conn:
                        self.assertEqual(conn.execute("SELECT id FROM synthetic_existing_guard").fetchall(), [(99,)])
                        self.assertIsNone(conn.execute("SELECT to_regclass('synthetic_restored_payload')").fetchone()[0])
                    with psycopg.connect(target_url) as conn:
                        self.assertIsNone(conn.execute("SELECT to_regclass('synthetic_restored_payload')").fetchone()[0])
                    # Explicit connection settings must also override hostile
                    # inherited hostaddr/database defaults in the checker, just
                    # as they do in the actual pg_restore subprocess.
                    result = subprocess.run([sys.executable, str(Path(recovery.__file__).resolve()),
                        "restore", str(archive), "--confirm-database", target_name], cwd=root,
                        env={**os.environ, "PGDATABASE": role, "PGHOSTADDR": "127.0.0.2",
                             "AUTO_PARTS_BACKUP_KEY_FILE": str(key_file),
                             "AUTO_PARTS_RESTORE_DATABASE_URL": target_url},
                        capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, "Restore CLI must work outside its module directory")
                    self.assertTrue(json.loads(result.stdout)["ok"])
                    self.assertEqual(result.stderr, "")
                    with psycopg.connect(target_url) as conn:
                        self.assertEqual(conn.execute("SELECT id FROM synthetic_restored_payload").fetchall(), [(42,)])
            finally:
                for name in reversed(created):
                    administration.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
                administration.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))

    def test_real_encrypted_backup_restore_retention_and_nonempty_guard(self):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        configured = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        parsed = urlparse(configured)
        self.assertIn(parsed.hostname, ("localhost", "127.0.0.1"))
        self.assertEqual(parsed.path, "/auto_parts_test")
        parameters = conninfo_to_dict(configured)
        suffix = uuid.uuid4().hex[:12]
        source_name, target_name = "autovalta_backup_test_" + suffix, "autovalta_restore_test_" + suffix
        source_url = make_conninfo(**{**parameters, "dbname": source_name})
        target_url = make_conninfo(**{**parameters, "dbname": target_name})
        with psycopg.connect(configured, autocommit=True) as administration:
            administration.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(source_name)))
            administration.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target_name)))
            try:
                fixture = b"synthetic-image-bytes-" * 80000
                with psycopg.connect(source_url) as conn:
                    conn.execute("CREATE TABLE auto_parts_recovery_fixture (id serial PRIMARY KEY, payload jsonb, image bytea)")
                    conn.execute("INSERT INTO auto_parts_recovery_fixture(payload,image) VALUES (%s::jsonb,%s)",
                                 ('{"name":"Tik izoliuotas bandymas","quick":80,"market":100}', fixture))
                with tempfile.TemporaryDirectory(prefix="autovalta-pg-recovery-test-") as temp:
                    root = Path(temp)
                    key_file = root / "keys" / "key"
                    directory = root / "archives"
                    recovery.generate_key(key_file)
                    first = recovery.backup(directory, key_file, source_url, retain=1)
                    first_file = directory / first["file"]
                    self.assertTrue(first_file.is_file())
                    self.assertNotIn(b"Tik izoliuotas", first_file.read_bytes())
                    self.assertEqual(first_file.stat().st_mode & 0o777, 0o600)
                    self.assertTrue(recovery.verify(first_file, key_file)["ok"])
                    with self.assertRaises(recovery.RecoveryError):
                        recovery.restore(first_file, key_file, target_url, "wrong-database")
                    self.assertTrue(recovery.restore(first_file, key_file, target_url, target_name)["ok"])
                    with psycopg.connect(target_url) as conn:
                        actual = conn.execute("SELECT id,payload,image FROM auto_parts_recovery_fixture").fetchall()
                        self.assertEqual(actual, [(1, {"name": "Tik izoliuotas bandymas", "quick": 80, "market": 100}, fixture)])
                        self.assertEqual(conn.execute("INSERT INTO auto_parts_recovery_fixture(payload) VALUES ('{}') RETURNING id").fetchone()[0], 2)
                    with self.assertRaisesRegex(recovery.RecoveryError, "nėra tuščia"):
                        recovery.restore(first_file, key_file, target_url, target_name)
                    with psycopg.connect(target_url) as conn:
                        self.assertEqual(conn.execute("SELECT count(*) FROM auto_parts_recovery_fixture").fetchone()[0], 2)
                    second = recovery.backup(directory, key_file, source_url, retain=1)
                    self.assertFalse(first_file.exists())
                    self.assertTrue((directory / second["file"]).exists())
                    self.assertTrue(recovery.status(directory)["healthy"])
                    self.assertFalse(list(directory.glob(".autovalta-backup-*")))
                    with self.assertRaises(recovery.RecoveryError):
                        recovery.backup(directory, key_file, "postgresql://fixture@127.0.0.1:1/missing?connect_timeout=1", retain=1)
                    self.assertTrue((directory / second["file"]).exists())
                    self.assertEqual(recovery.status(directory)["state"], "failed")
                    self.assertFalse(list(directory.glob(".autovalta-backup-*")))
            finally:
                administration.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(target_name)))
                administration.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(source_name)))


if __name__ == "__main__":
    unittest.main()
