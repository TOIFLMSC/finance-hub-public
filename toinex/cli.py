"""Run only in an interactive, trusted terminal with a private state directory."""
import argparse
import getpass
import os
import secrets
import sys
import time
import warnings
from pathlib import Path

import pyotp
import segno

from .auth import OWNER_ID, Owner, valid_credentials


def private_file(path):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    return os.fdopen(fd, "wb")


def load(directory, *, create=False):
    directory = Path(directory)
    if not directory.is_absolute() or not directory.is_dir():
        raise ValueError()
    if os.name == "posix" and directory.stat().st_mode & 0o077:
        raise ValueError()
    keys = [directory / "totp.key", directory / "pin.key"]
    database = directory / "owner.sqlite3"
    if create and not database.exists() and not any(key.exists() for key in keys):
        for key in keys:
            with private_file(key) as output:
                output.write(secrets.token_bytes(32))
        private_file(database).close()
    for path in [*keys, database]:
        if path.is_symlink() or (path.exists() and os.name == "posix" and path.stat().st_mode & 0o077):
            raise ValueError()
    return Owner(database, *(key.read_bytes() for key in keys), create=create)


def confirmed(label):
    value = getpass.getpass(label + " ")
    if value != getpass.getpass("Повторите " + label + " "):
        raise ValueError()
    return value


def setup(owner):
    old = None
    if owner.configured():
        old = {"login": input("Текущий логин: "), "password": getpass.getpass("Текущий пароль: "),
               "pin": getpass.getpass("Текущий PIN: ")}
        print("Сохраните старую запись в Google Authenticator до успешного завершения смены защиты.")
    login = input("Новый логин: ").strip(" ")
    password = confirmed("пароль (от 14 символов):")
    if not valid_credentials(login, password):
        raise ValueError()
    pin = confirmed("PIN (6 цифр):")
    secret = pyotp.random_base32()
    uri = pyotp.TOTP(secret).provisioning_uri(name=OWNER_ID, issuer_name="Finance Hub")
    deadline = time.monotonic() + 600
    segno.make(uri, micro=False).terminal(compact=True)
    code = getpass.getpass("Код из Google Authenticator: ")
    if old is not None:
        old["code"] = getpass.getpass("Текущий или резервный код: ")
    if time.monotonic() >= deadline or input("Завершить все сеансы и сохранить? [да] ") != "да":
        raise ValueError()
    codes = owner.enroll(login, password, pin, secret, code, old)
    print("Сохраните одноразовые коды в менеджере паролей. Дождитесь следующего кода для входа.")
    print(*codes, sep="\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["setup", "revoke-all"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty() or not sys.stderr.isatty():
        raise SystemExit("Нужен закрытый терминал.")
    os.umask(0o077)
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        owner = load(args.directory, create=args.action == "setup")
        if args.action == "setup":
            setup(owner)
        elif input("Отозвать все устройства? [да] ") == "да":
            owner.revoke_all()
    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - suppress secret inputs and file paths
        raise SystemExit("Проверьте каталог, ключи, введённые данные и подтверждение.") from None


if __name__ == "__main__":
    main()
