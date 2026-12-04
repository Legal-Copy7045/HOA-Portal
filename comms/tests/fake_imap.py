"""A fake IMAP server for the association inbox tests (no network, fictional
mail only). It speaks the small part of imaplib.IMAP4_SSL the reader uses and
records every command, so a test can prove nothing was ever deleted."""

from __future__ import annotations

import imaplib
import re


class FakeMailbox:
    """The server side: folders of (uid, raw bytes, flags)."""

    def __init__(self, *, password: str = "fictional-password", move: bool = True):  # noqa: S107
        self.password = password
        self.folders: dict[str, dict[int, list]] = {"INBOX": {}, "Trash": {}}
        self.next_uid = {"INBOX": 1, "Trash": 1}
        self.uidvalidity = 7
        self.commands: list[tuple] = []
        self.capabilities = ("IMAP4REV1", "MOVE") if move else ("IMAP4REV1",)
        self.logins = 0

    def deliver(self, raw: bytes, folder: str = "INBOX") -> int:
        self.folders.setdefault(folder, {})
        self.next_uid.setdefault(folder, 1)
        uid = self.next_uid[folder]
        self.next_uid[folder] += 1
        self.folders[folder][uid] = [raw, set()]
        return uid

    def factory(self):
        box = self

        class Conn:
            def __init__(self, host, port, ssl_context=None, timeout=None):
                self.selected = None
                self.capabilities = box.capabilities
                box.commands.append(("connect", host, port))

            def login(self, user, password):
                box.commands.append(("login", user))
                if password != box.password:
                    raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")
                box.logins += 1
                return "OK", [b"logged in"]

            def select(self, folder):
                name = folder.strip('"')
                box.commands.append(("select", name))
                if name not in box.folders:
                    return "NO", [b"no such folder"]
                self.selected = name
                return "OK", [str(len(box.folders[name])).encode()]

            def response(self, code):
                if code == "UIDVALIDITY":
                    return code, [str(box.uidvalidity).encode()]
                return code, [None]

            def create(self, folder):
                name = folder.strip('"')
                box.commands.append(("create", name))
                box.folders.setdefault(name, {})
                box.next_uid.setdefault(name, 1)
                return "OK", [b"created"]

            def list(self):
                lines = []
                for name in box.folders:
                    flags = "\\HasNoChildren \\Trash" if name == "Trash" else "\\HasNoChildren"
                    lines.append(f'({flags}) "." "{name}"'.encode())
                return "OK", lines

            def logout(self):
                box.commands.append(("logout",))
                return "BYE", [b""]

            def uid(self, command, *args):
                command = command.upper()
                box.commands.append(("uid", command, *args))
                folder = box.folders[self.selected]
                if command == "SEARCH":
                    criteria = [a for a in args if a is not None]
                    if criteria[0].startswith("UID "):
                        start = int(criteria[0].split()[1].split(":")[0])
                        found = [u for u in sorted(folder) if u >= start]
                        if not found and folder:
                            found = [max(folder)]  # what IMAP does for N:* past the end
                        return "OK", [" ".join(map(str, found)).encode()]
                    if criteria[0] == "HEADER":
                        wanted = criteria[2].strip('"').lower()
                        found = []
                        for u, (raw, _flags) in folder.items():
                            head = raw.split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0].lower()
                            if wanted.encode() in head:
                                found.append(u)
                        return "OK", [" ".join(map(str, found)).encode()]
                    return "BAD", [b"unknown search"]
                uid = int(args[0])
                if uid not in folder:
                    return "NO", [b"no such message"]
                raw, flags = folder[uid]
                if command == "FETCH":
                    part = args[1]
                    if "RFC822.SIZE" in part:
                        return "OK", [f"1 (UID {uid} RFC822.SIZE {len(raw)})".encode()]
                    if "HEADER" in part:
                        head = re.split(rb"\r?\n\r?\n", raw, maxsplit=1)[0] + b"\r\n\r\n"
                        return "OK", [(b"1 (UID %d BODY[HEADER] {%d}" % (uid, len(head)), head)]
                    return "OK", [(b"1 (UID %d BODY[] {%d}" % (uid, len(raw)), raw), b")"]
                if command in ("MOVE", "COPY"):
                    target = args[1].strip('"')
                    if target not in box.folders:
                        return "NO", [b"[TRYCREATE] no such folder"]
                    box.deliver(raw, target)
                    if command == "MOVE":
                        del folder[uid]
                    return "OK", [b"done"]
                if command == "STORE":
                    flags.add(args[2].strip("()"))
                    return "OK", [b"stored"]
                return "BAD", [b"unknown command"]

        return Conn

    # --- What tests check --------------------------------------------------------------------
    def deleted_anything(self) -> bool:
        """Any EXPUNGE, or any \\Deleted flag set (moving is not deleting)."""
        for cmd in self.commands:
            if cmd[0] == "uid" and cmd[1] == "EXPUNGE":
                return True
            if cmd[0] == "uid" and cmd[1] == "STORE" and "Deleted" in str(cmd[3:]):
                return True
            if cmd[0] == "expunge":
                return True
        return False
