"""Studio workspace invitations and short-lived local browser sessions."""

import argparse
import hashlib
import os
import secrets
import time
from threading import RLock
from uuid import uuid4

from .storage import ROOT, Store, identifier, read, write

SESSION_SECONDS = 12 * 60 * 60


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Accounts:
    def __init__(self, root):
        self.root = root / "accounts"
        self.root.mkdir(exist_ok=True, mode=0o700)
        self.sessions = {}
        self.lock = RLock()

    def record(self, account):
        return self.root / (identifier(account) + ".json")

    def issue(self, output, account=None):
        record = self.record(account) if account else self.record(str(uuid4()))
        if account and not record.is_file():
            raise FileNotFoundError("Espaço de trabalho não encontrado.")
        code = record.stem + "." + secrets.token_urlsafe(32)
        descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="ascii") as stream:
                stream.write(code + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            write(record, {"credential": digest(code)})
        except Exception:
            output.unlink(missing_ok=True)
            raise
        return record.stem

    def credential(self, account):
        try:
            return read(self.record(account))["credential"]
        except (FileNotFoundError, ValueError):
            return None

    def login(self, code):
        if not isinstance(code, str):
            return None
        account, separator, secret = code.partition(".")
        if not separator or len(secret) != 43:
            return None
        credential = self.credential(account)
        if not credential or not secrets.compare_digest(credential, digest(code)):
            return None
        token = secrets.token_urlsafe(32)
        with self.lock:
            clock = time.monotonic()
            self.sessions = {key: item for key, item in self.sessions.items() if item[2] > clock}
            if len(self.sessions) >= 4096:
                return None
            self.sessions[digest(token)] = (account, credential, clock + SESSION_SECONDS)
        return token

    def authenticate(self, token):
        with self.lock:
            session = self.sessions.get(digest(token))
            if session:
                account, credential, until = session
                if until > time.monotonic() and credential == self.credential(account):
                    return account
        return None

    def revoke(self, account, token=None):
        with self.lock:
            if token:
                self.sessions.pop(digest(token), None)
            else:
                self.sessions = {key: item for key, item in self.sessions.items() if item[0] != account}


def main():
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New private file for the access code")
    parser.add_argument("--rotate", help="Replace the code for this workspace and invalidate its sessions")
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(ROOT):
        parser.error("Escolha um arquivo privado fora do checkout.")
    try:
        account = Accounts(Store(args.data_dir).root).issue(args.output, args.rotate)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Espaço de trabalho: {account}")


if __name__ == "__main__":
    main()
