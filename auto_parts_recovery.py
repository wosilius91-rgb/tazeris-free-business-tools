"""Opt-in PostgreSQL recovery tooling; never runs from the web application's startup.

Archives are streamed into authenticated encryption, with no plaintext dump saved
during backup. Restore authenticates the entire archive before connecting to the
explicitly selected empty destination. All database URLs stay out of argv/logs.
"""
import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
from threading import Timer
import time
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = b"AUTOVALTA-PG-ENC\x01"
HEADER_SIZE = len(MAGIC) + 8 + 12
CHUNK = 1024 * 1024
STATUS_FILE = "backup-status.json"
ARCHIVE_NAME = re.compile(r"autovalta-\d{8}T\d{12}Z-[0-9a-f]{12}\.pgdump\.enc\Z")
PG_ENV = {
    "dbname": "PGDATABASE", "host": "PGHOST", "hostaddr": "PGHOSTADDR",
    "port": "PGPORT", "user": "PGUSER", "password": "PGPASSWORD",
    "passfile": "PGPASSFILE", "service": "PGSERVICE", "options": "PGOPTIONS",
    "connect_timeout": "PGCONNECT_TIMEOUT", "application_name": "PGAPPNAME",
    "client_encoding": "PGCLIENTENCODING", "sslmode": "PGSSLMODE",
    "sslcert": "PGSSLCERT", "sslkey": "PGSSLKEY", "sslrootcert": "PGSSLROOTCERT",
    "sslcrl": "PGSSLCRL", "sslcrldir": "PGSSLCRLDIR",
    "ssl_min_protocol_version": "PGSSLMINPROTOCOLVERSION",
    "ssl_max_protocol_version": "PGSSLMAXPROTOCOLVERSION",
    "sslnegotiation": "PGSSLNEGOTIATION", "channel_binding": "PGCHANNELBINDING",
    "target_session_attrs": "PGTARGETSESSIONATTRS", "gssencmode": "PGGSSENCMODE",
    "krbsrvname": "PGKRBSRVNAME", "gsslib": "PGGSSLIB", "requirepeer": "PGREQUIREPEER",
}


class RecoveryError(Exception):
    """An operator-facing error containing no credentials or database records."""


def _utc(timestamp=None):
    return datetime.fromtimestamp(time.time() if timestamp is None else timestamp, timezone.utc).isoformat()


def _private_directory(value):
    if not value:
        raise RecoveryError("Nenurodytas privatus atsarginių kopijų katalogas.")
    path = Path(value).absolute()
    if path.is_symlink():
        raise RecoveryError("Atsarginių kopijų katalogas negali būti simbolinė nuoroda.")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RecoveryError("Atsarginių kopijų katalogas turi priklausyti vykdytojui ir turėti 0700 teises.")
    return path


@contextmanager
def _private_file(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise RecoveryError("Nepavyko atverti privataus failo.") from None
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RecoveryError("Privatus failas turi priklausyti vykdytojui ir turėti 0600 teises.")
        yield source


def generate_key(path):
    if not path:
        raise RecoveryError("Nenurodytas šifravimo rakto failas.")
    path = Path(path).absolute()
    _private_directory(path.parent)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise RecoveryError("Rakto failas jau yra arba jo negalima sukurti; esamas raktas nekeistas.") from None
    with os.fdopen(fd, "wb") as target:
        target.write(base64.b64encode(os.urandom(32)) + b"\n")
        target.flush()
        os.fsync(target.fileno())
    return {"ok": True, "action": "keygen"}


def _key(path, directory=None):
    if not path:
        raise RecoveryError("Nenurodytas šifravimo rakto failas.")
    if directory and Path(path).resolve().is_relative_to(directory.resolve()):
        raise RecoveryError("Šifravimo raktą laikykite atskirai nuo atsarginių kopijų katalogo.")
    with _private_file(path) as source:
        try:
            result = base64.b64decode(source.read(100).strip(), validate=True)
        except ValueError:
            raise RecoveryError("Netinkamas šifravimo rakto formatas.") from None
    if len(result) != 32:
        raise RecoveryError("Šifravimo raktas turi būti 32 atsitiktinių baitų.")
    return result


def _binary(name):
    directory = os.environ.get("AUTO_PARTS_PG_BIN_DIR")
    path = str(Path(directory) / name) if directory else shutil.which(name)
    if not path or not os.path.isfile(path) or not os.access(path, os.X_OK):
        raise RecoveryError("Nerasta PostgreSQL programa " + name + ".")
    return path


def _pg_environment(url):
    if not url:
        raise RecoveryError("Nenurodyta atskira atsarginės kopijos arba atkūrimo duomenų bazės jungtis.")
    from psycopg.conninfo import conninfo_to_dict
    try:
        parameters = conninfo_to_dict(url)
    except Exception:
        raise RecoveryError("Netinkama PostgreSQL jungties konfigūracija.") from None
    if set(parameters) - PG_ENV.keys():
        raise RecoveryError("Jungtyje yra nepalaikomų parametrų; naudokite PostgreSQL paslaugos konfigūraciją.")
    # Never accidentally inherit a different database, password or service.
    env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    env.update({PG_ENV[key]: value for key, value in parameters.items()})
    env.setdefault("PGCONNECT_TIMEOUT", "15")
    env["PGAPPNAME"] = "autovalta-recovery"
    # For service= connections, preserve only the explicitly selected service file.
    if "service" in parameters and os.environ.get("PGSERVICEFILE"):
        env["PGSERVICEFILE"] = os.environ["PGSERVICEFILE"]
    return env


@contextmanager
def _process(arguments, env, *, timeout=1800, stdin=None, stdout=None):
    if not 1 <= timeout <= 86400:
        raise RecoveryError("Netinkamas operacijos laiko limitas.")
    timed_out = []
    try:
        process = subprocess.Popen(arguments, env=env, stdin=stdin, stdout=stdout,
                                   stderr=subprocess.DEVNULL)
    except OSError:
        raise RecoveryError("Nepavyko paleisti PostgreSQL programos.") from None
    def stop():
        timed_out.append(True)
        try:
            process.kill()
        except ProcessLookupError:
            pass
    timer = Timer(timeout, stop)
    timer.daemon = True
    timer.start()
    try:
        yield process
        code = process.wait()
        if timed_out:
            raise RecoveryError("PostgreSQL operacija viršijo nustatytą laiko limitą.")
        if code:
            raise RecoveryError("PostgreSQL operacija nepavyko. Patikrinkite prieigą ir klientų programų versiją.")
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
        process.wait()
        if process.stdout:
            process.stdout.close()


def _encrypt(source, target, key):
    timestamp = int(time.time())
    nonce = os.urandom(12)
    header = MAGIC + struct.pack(">Q", timestamp) + nonce
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(header)
    target.write(header)
    prefix = b""
    count = 0
    while chunk := source.read(CHUNK):
        prefix = (prefix + chunk)[:5]
        count += len(chunk)
        target.write(encryptor.update(chunk))
    if prefix != b"PGDMP":
        raise RecoveryError("PostgreSQL nepateikė tinkamos atsarginės kopijos.")
    target.write(encryptor.finalize() + encryptor.tag)
    return {"created_at": _utc(timestamp), "plain_bytes": count}


def _decrypt(source, key, target=None):
    source.seek(0, os.SEEK_END)
    size = source.tell()
    source.seek(0)
    header = source.read(HEADER_SIZE)
    if size < HEADER_SIZE + 21 or not header.startswith(MAGIC):
        raise RecoveryError("Netinkamas atsarginės kopijos formatas.")
    decryptor = Cipher(algorithms.AES(key), modes.GCM(header[-12:])).decryptor()
    decryptor.authenticate_additional_data(header)
    remaining = size - HEADER_SIZE - 16
    digest, prefix = hashlib.sha256(), b""
    while remaining:
        chunk = source.read(min(CHUNK, remaining))
        if not chunk:
            raise RecoveryError("Atsarginė kopija nutrūkusi.")
        remaining -= len(chunk)
        plain = decryptor.update(chunk)
        prefix = (prefix + plain)[:5]
        digest.update(plain)
        if target is not None:
            target.write(plain)
    try:
        tail = decryptor.finalize_with_tag(source.read(16))
    except (InvalidTag, ValueError):
        raise RecoveryError("Atsarginė kopija pažeista arba parinktas netinkamas šifravimo raktas.") from None
    if prefix != b"PGDMP":
        raise RecoveryError("Failas nėra PostgreSQL atsarginė kopija.")
    if target is not None:
        target.write(tail)
        target.seek(0)
    return {"created_at": _utc(struct.unpack(">Q", header[len(MAGIC):len(MAGIC) + 8])[0]),
            "encrypted_bytes": size, "plain_sha256": digest.hexdigest()}


def _atomic_json(directory, name, data):
    fd, temporary = tempfile.mkstemp(prefix=".autovalta-status-", dir=directory)
    try:
        with os.fdopen(fd, "w") as target:
            json.dump(data, target, ensure_ascii=False)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, directory / name)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _record(directory, success=None):
    previous = {}
    try:
        with _private_file(directory / STATUS_FILE) as source:
            previous = json.loads(source.read(8192))
    except (RecoveryError, ValueError):
        pass
    last = success or (previous.get("last_success") if isinstance(previous, dict) else None)
    _atomic_json(directory, STATUS_FILE, {"last_attempt": _utc(),
                 "last_result": "ok" if success else "failed", "last_success": last})


def backup(directory, key_file, database_url, *, retain=14, timeout=1800):
    if type(retain) is not int or not 1 <= retain <= 365:
        raise RecoveryError("Kopijų skaičius turi būti nuo 1 iki 365.")
    directory = _private_directory(directory)
    # One writer: retention cannot delete a concurrently produced archive.
    import fcntl
    lock_fd = os.open(directory / ".backup.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(lock_fd, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RecoveryError("Kita atsarginė kopija jau ruošiama.") from None
        temporary = None
        try:
            key = _key(key_file, directory)
            env = _pg_environment(database_url)
            command = [_binary("pg_dump"), "--format=custom", "--no-owner", "--no-acl", "--no-password"]
            fd, temporary = tempfile.mkstemp(prefix=".autovalta-backup-", dir=directory)
            with os.fdopen(fd, "wb") as target:
                with _process(command, env, timeout=timeout, stdout=subprocess.PIPE) as process:
                    _encrypt(process.stdout, target, key)
                target.flush()
                os.fsync(target.fileno())
            with _private_file(temporary) as source:
                checked = _decrypt(source, key)
            name = "autovalta-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:12] + ".pgdump.enc"
            os.replace(temporary, directory / name)
            result = {"file": name, "created_at": checked["created_at"], "bytes": checked["encrypted_bytes"]}
            _record(directory, result)
            archives = sorted((p for p in directory.iterdir() if ARCHIVE_NAME.fullmatch(p.name)
                               and p.is_file() and not p.is_symlink()), key=lambda p: p.name, reverse=True)
            for older in archives[retain:]:
                older.unlink()
            with _directory_sync(directory):
                pass
            return {"ok": True, "action": "backup", **result, "retained": min(len(archives), retain)}
        except Exception:
            _record(directory)
            raise
        finally:
            if temporary:
                Path(temporary).unlink(missing_ok=True)


@contextmanager
def _directory_sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
        yield
    finally:
        os.close(fd)


def verify(archive, key_file):
    key = _key(key_file)
    with _private_file(archive) as source:
        result = _decrypt(source, key)
    return {"ok": True, "action": "verify", **result}


def _destination_check_result(confirm):
    """Run only in the isolated checker process with the restore environment."""
    import psycopg
    try:
        with psycopg.connect("", connect_timeout=15) as conn:
            if conn.info.dbname != confirm:
                return 2
            occupied = conn.execute("""SELECT
                EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema') OR
                EXISTS(SELECT 1 FROM pg_namespace WHERE nspname !~ '^pg_'
                    AND nspname NOT IN ('information_schema','public')) OR
                EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                    WHERE n.nspname='public') OR
                EXISTS(SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
                    WHERE n.nspname='public')""").fetchone()[0]
            if occupied:
                return 3
    except Exception:
        return 1
    return 0


def _check_destination(env, confirm):
    if not isinstance(confirm, str) or not confirm:
        raise RecoveryError("Atkūrimui būtina aiškiai patvirtinti tuščios paskirties bazės pavadinimą.")
    # libpq reads PG* defaults from the process environment. Checking in this
    # process could approve a different destination than pg_restore, whose
    # environment deliberately excludes inherited connection settings. Use the
    # same sanitized environment for both, without changing global os.environ
    # or placing a database URL/password in argv. Only fixed exit codes return.
    checker = ("import os,runpy; "
               "check=runpy.run_path(os.environ.pop('AUTO_PARTS_RECOVERY_MODULE'))['_destination_check_result']; "
               "raise SystemExit(check(os.environ.pop('AUTO_PARTS_RECOVERY_CONFIRM_DATABASE')))")
    check_env = dict(env, AUTO_PARTS_RECOVERY_MODULE=str(Path(__file__).resolve()),
                     AUTO_PARTS_RECOVERY_CONFIRM_DATABASE=confirm)
    try:
        result = subprocess.run([sys.executable, "-c", checker], env=check_env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise RecoveryError("Nepavyko patikrinti atkūrimo duomenų bazės.") from None
    if result.returncode == 2:
        raise RecoveryError("Patvirtintas pavadinimas nesutampa su atkūrimo duomenų baze.")
    if result.returncode == 3:
        raise RecoveryError("Paskirties bazė nėra tuščia. Esami duomenys nekeičiami.")
    if result.returncode:
        raise RecoveryError("Nepavyko patikrinti atkūrimo duomenų bazės.")


def restore(archive, key_file, database_url, confirm_database, *, timeout=1800):
    key = _key(key_file)
    env = _pg_environment(database_url)
    binary = _binary("pg_restore")
    # TemporaryFile is private and unlinked on supported POSIX hosts. No database
    # write starts until the entire authentication tag has been validated.
    with _private_file(archive) as source, tempfile.TemporaryFile() as plain:
        _decrypt(source, key, plain)
        _check_destination(env, confirm_database)
        command = [binary, "--dbname=", "--single-transaction", "--exit-on-error",
                   "--no-owner", "--no-acl", "--no-password"]
        with _process(command, env, timeout=timeout, stdin=plain, stdout=subprocess.DEVNULL):
            pass
    return {"ok": True, "action": "restore"}


def status(directory=None, *, max_age_hours=26):
    """Safe status only; does not create files, decrypt archives or contact a DB."""
    directory = directory or os.environ.get("AUTO_PARTS_BACKUP_DIRECTORY")
    if not directory:
        return {"configured": False, "healthy": False, "state": "not_configured"}
    try:
        path = Path(directory)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RecoveryError("Invalid directory")
        with _private_file(path / STATUS_FILE) as source:
            record = json.loads(source.read(8192))
        last = record.get("last_success")
        if not isinstance(last, dict) or not ARCHIVE_NAME.fullmatch(last.get("file", "")):
            raise RecoveryError("Missing backup")
        with _private_file(path / last["file"]) as source:
            if os.fstat(source.fileno()).st_size != last.get("bytes"):
                raise RecoveryError("Changed backup")
        when = datetime.fromisoformat(last["created_at"])
        age = (datetime.now(timezone.utc) - when).total_seconds() / 3600
        healthy = record.get("last_result") == "ok" and 0 <= age <= max_age_hours
        return {"configured": True, "healthy": healthy,
                "state": "recent" if healthy else "failed" if record.get("last_result") == "failed" else "stale",
                "last_success_at": last["created_at"], "last_attempt_at": record.get("last_attempt")}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RecoveryError):
        return {"configured": True, "healthy": False, "state": "unverified"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="AUTOVALTA šifruotos PostgreSQL atsarginės kopijos")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("keygen", "backup", "verify", "restore", "status"):
        child = commands.add_parser(action)
        if action != "status":
            child.add_argument("--key-file", default=os.environ.get("AUTO_PARTS_BACKUP_KEY_FILE"))
        if action in ("backup", "status"):
            child.add_argument("--directory", default=os.environ.get("AUTO_PARTS_BACKUP_DIRECTORY"))
        if action in ("verify", "restore"):
            child.add_argument("archive")
        if action in ("backup", "restore"):
            child.add_argument("--timeout", type=int, default=1800)
        if action == "backup":
            child.add_argument("--retain", type=int, default=14)
        if action == "restore":
            child.add_argument("--confirm-database", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "keygen":
            result = generate_key(args.key_file)
        elif args.action == "backup":
            result = backup(args.directory, args.key_file, os.environ.get("AUTO_PARTS_BACKUP_DATABASE_URL"),
                            retain=args.retain, timeout=args.timeout)
        elif args.action == "verify":
            result = verify(args.archive, args.key_file)
        elif args.action == "restore":
            result = restore(args.archive, args.key_file, os.environ.get("AUTO_PARTS_RESTORE_DATABASE_URL"),
                             args.confirm_database, timeout=args.timeout)
        else:
            result = status(args.directory)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if args.action != "status" or result.get("healthy") else 1
    except Exception as exc:
        # PostgreSQL exceptions may contain credentials, server names and queries.
        message = str(exc) if isinstance(exc, RecoveryError) else "Operacija nepavyko; patikrinkite privačią hostingo konfigūraciją."
        print(json.dumps({"ok": False, "action": args.action, "error": message}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
