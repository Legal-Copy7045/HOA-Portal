"""The masker: turn a restored copy of production into test data (D132).

Given a database that is a *copy* of production (restored from a backup into
a temporary database on the production server, never the live one), this
rewrites it in place so it can go to the test box:

* every person, business, address, phone number and email becomes a
  consistent fictional one (``core/maskcopy_fields.py`` says what each field
  is). Consistent within one copy: a random salt is made for each copy and
  never stored, the distinct real values are ordered by a keyed hash under
  that salt and numbered, and the n-th value becomes the n-th fictional one.
  So the same real person is the same fictional person everywhere in the
  copy (their login, person record, history rows, ARC sign-offs...), and a
  different one in the next copy;
* the homes keep their lot numbers and house numbers; only street names
  become fictional, so the 44-home structure stays;
* free text becomes placeholder text of about the same length; uploaded
  files become placeholders of the same type (written on the test box, so no
  real file is ever in the copy);
* payment tokens, Stripe ids, bank links and feeds, every Keys-and-
  connections credential, sessions, passkeys and authenticator apps, recovery
  codes, invitations and other links, and source IP addresses are removed or
  replaced by meaningless values;
* amounts, dates, balances, budgets, the ledger, vote counts, workflow
  states and the audit log's structure are kept.

Secret ballots stay unlinkable: the permanent secret-choice tables (D56) are
not touched at all, and the sealed mixing pool (D68, sealed with
production's key and adjacent to its participation rows) is dropped. No
step joins a choice to a person.

Append-only data. This is the only place in the portal where append-only
rows (financial, decision, vote and audit records) are rewritten, and it
only ever runs on a copy: ``check_target`` refuses the live database by name
and refuses any database whose name does not mark it as a mask copy (or a
test database). It runs as the migration/owner role, before the portal ever
starts on the copy; for each table it switches off that table's own
triggers (the append-only and freeze guards), rewrites, and switches exactly
those triggers back on, in one transaction.

Last, a residual scan: every row of every table in the copy, as text, is
searched for every real name, email, phone, street and business name the
masker replaced. If any survives (a new field nobody classified as personal,
say), the copy is refused and names the table and column, never the value.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import re
import secrets
from dataclasses import dataclass, field

from django.apps import apps
from django.conf import settings
from django.db import connections, models, transaction

from core import maskcopy_fields as F

COPY_ALIAS = "maskcopy"
TEXT_TYPES = (
    models.CharField,
    models.TextField,
    models.FileField,
    models.JSONField,
    models.BinaryField,
    models.GenericIPAddressField,
)
MAPPED = {
    F.NAME,
    F.ORG,
    F.EMAIL,
    F.PHONE,
    F.STREET,
    F.ADDRESS,
    F.CITY,
    F.ZIP,
    F.TOWN_LINE,
    F.CONTACT,
}
FILE_CATS = {F.FILE, F.FILE_KEEPNAME, F.FILENAME, F.FILE_SHA}
SCAN_MIN_LENGTH = 5

FIRST = [
    "Avery",
    "Blake",
    "Casey",
    "Dana",
    "Emery",
    "Finley",
    "Gray",
    "Harper",
    "Indy",
    "Jules",
    "Kai",
    "Lane",
    "Morgan",
    "Noel",
    "Oakley",
    "Parker",
    "Quinn",
    "Reese",
    "Sage",
    "Taylor",
    "Uri",
    "Val",
    "Wren",
    "Ximena",
    "Yael",
    "Zion",
    "Arden",
    "Bryn",
    "Cody",
    "Drew",
    "Ellis",
    "Frankie",
    "Glen",
    "Hollis",
    "Ira",
    "Jody",
    "Kendall",
    "Lee",
    "Marlo",
    "Nico",
]
LAST = [
    "Ashbrook",
    "Birchfield",
    "Cobblestone",
    "Dellwood",
    "Elmsworth",
    "Fernhollow",
    "Glenmoor",
    "Hazelton",
    "Ivydale",
    "Juniperton",
    "Kestrelby",
    "Larkspur",
    "Maplecrest",
    "Nettlefold",
    "Oakhurst",
    "Pinewick",
    "Quarrydale",
    "Rosethorn",
    "Sedgefield",
    "Thistlewood",
    "Underhill",
    "Valebrook",
    "Willowmere",
    "Yarrowby",
    "Zephyrfield",
    "Amberlee",
    "Brackenridge",
    "Cloverdale",
    "Driftwood",
    "Evergreen",
    "Foxglove",
    "Goldcrest",
    "Heathmoor",
    "Ironwood",
    "Juneberry",
    "Kingsmere",
    "Lindenhall",
    "Meadowbank",
    "Northcote",
    "Orchardley",
]
STREET_A = [
    "Aspen",
    "Birch",
    "Cedar",
    "Dogwood",
    "Elm",
    "Fir",
    "Ginkgo",
    "Hawthorn",
    "Ironbark",
    "Juniper",
    "Larch",
    "Magnolia",
    "Poplar",
    "Rowan",
    "Sycamore",
]
STREET_B = ("Test Lane", "Test Way", "Test Court", "Test Drive", "Test Road", "Test Circle")
TOWNS = [
    "Testville",
    "Sampleton",
    "Mockford",
    "Placeholder",
    "Fauxburg",
    "Demoton",
    "Exampleton",
    "Fictiondale",
    "Pretendham",
    "Specimen",
]
AREA_CODES = ("610", "484", "717", "215", "267", "570", "814", "412", "724", "878")
_LOREM = (
    "Placeholder text for the test copy. The original was replaced so that no personal "
    "details leave production. "
)
_EXT_RE = re.compile(r"\.([A-Za-z0-9]{1,5})$")
_EXTS = {
    "pdf",
    "png",
    "jpg",
    "jpeg",
    "gif",
    "webp",
    "heic",
    "txt",
    "csv",
    "docx",
    "xlsx",
    "doc",
    "xls",
    "zip",
    "json",
    "ofx",
    "qfx",
}


class MaskError(Exception):
    """The masker refused or failed; the message names no personal value."""


# --- What is classified -------------------------------------------------------------------


def _base_label(model) -> str | None:
    base = getattr(model, "instance_type", None)  # simple_history's historical models
    return base._meta.label if base is not None else None


def classify(model, fld) -> str | None:
    label = model._meta.label
    if label in F.FIELDS and fld.name in F.FIELDS[label]:
        return F.FIELDS[label][fld.name]
    base = _base_label(model)
    if base:
        if fld.name in F.HISTORY_FIELDS:
            return F.HISTORY_FIELDS[fld.name]
        return F.FIELDS.get(base, {}).get(fld.name)
    return None


def default_value(model, fld) -> str:
    """The portal's own wording for a ``DEFAULT`` field (EXP-005)."""
    import importlib

    label = _base_label(model) or model._meta.label
    module, name = F.DEFAULT_VALUES[(label, fld.name)]
    return str(getattr(importlib.import_module(module), name))


def own_words(model, fld) -> str | None:
    """The portal's own sentence kept in this ``TEXT`` field (``F.OWN_WORDS``), if any."""
    import importlib

    place = F.OWN_WORDS.get((_base_label(model) or model._meta.label, fld.name))
    return str(getattr(importlib.import_module(place[0]), place[1])) if place else None


def dropped(model) -> bool:
    return model._meta.label in F.DROPPED or model._meta.db_table in F.DROPPED_TABLES


def text_fields(model) -> list:
    return [f for f in model._meta.concrete_fields if isinstance(f, TEXT_TYPES)]


def unclassified() -> list[str]:
    """Every text-holding field with no classification: must be empty."""
    missing = []
    for model in apps.get_models():
        if dropped(model) or not model._meta.managed:
            continue
        for fld in text_fields(model):
            cat = classify(model, fld)
            if cat is None:
                missing.append(f"{model._meta.label}.{fld.name}")
            elif cat not in F.CATEGORIES:
                missing.append(f"{model._meta.label}.{fld.name} (unknown category {cat})")
            elif (
                cat == F.DEFAULT
                and (
                    (_base_label(model) or model._meta.label),
                    fld.name,
                )
                not in F.DEFAULT_VALUES
            ):
                missing.append(f"{model._meta.label}.{fld.name} (no default wording)")
    return sorted(missing)


def stale_entries() -> list[str]:
    """Classifications naming a model or field that no longer exists."""
    out = []
    for label, fields in F.FIELDS.items():
        try:
            model = apps.get_model(label)
        except LookupError:
            out.append(label)
            continue
        names = {f.name for f in text_fields(model)}
        out += [f"{label}.{n}" for n in fields if n not in names]
    for label in F.DROPPED:
        try:
            apps.get_model(label)
        except LookupError:
            out.append(label)
    return out


# --- The target database ------------------------------------------------------------------


def check_target(alias: str) -> str:
    """Refuse anything but a copy: never the live database (by its configured
    name), and only a database named as a mask copy (or a test database)."""
    conf = connections[alias].settings_dict
    name = str(conf.get("NAME") or "")
    live = str(getattr(settings, "LIVE_DATABASE_NAME", "") or "")
    default = connections["default"].settings_dict
    same_as_portal = alias != "default" and (
        str(default.get("NAME") or ""),
        str(default.get("HOST") or ""),
        str(default.get("PORT") or ""),
    ) == (name, str(conf.get("HOST") or ""), str(conf.get("PORT") or ""))
    if not name or name == live or same_as_portal:
        raise MaskError("Refusing: that is the live database. The masker only runs on a copy.")
    if not (re.fullmatch(r"hoa_maskcopy_[a-z0-9_]{1,40}", name) or name.startswith("test_")):
        raise MaskError(
            "Refusing: the masker only runs on a temporary copy named hoa_maskcopy_<stamp>."
        )
    return name


@contextlib.contextmanager
def copy_database(name: str):
    """A connection alias for the temporary copy, with the default
    database's settings (the owner role) and another name."""
    if not re.fullmatch(r"hoa_maskcopy_[a-z0-9_]{1,40}", name):
        raise MaskError("The copy's name must be hoa_maskcopy_<stamp>.")
    conf = dict(connections.settings["default"])
    conf["NAME"] = name
    connections.settings[COPY_ALIAS] = conf
    try:
        yield COPY_ALIAS
    finally:
        with contextlib.suppress(Exception):
            connections[COPY_ALIAS].close()
        connections.settings.pop(COPY_ALIAS, None)
        with contextlib.suppress(AttributeError, KeyError):
            delattr(connections._connections, COPY_ALIAS)


# --- Fictional values ---------------------------------------------------------------------


def _key(cat: str, value: str) -> str:
    v = re.sub(r"\s+", " ", str(value)).strip().casefold()
    if cat == F.PHONE:
        return re.sub(r"\D", "", v)
    return v


def fake_name(i: int) -> str:
    first, last = FIRST[i % len(FIRST)], LAST[(i // len(FIRST)) % len(LAST)]
    extra = i // (len(FIRST) * len(LAST))
    return f"{first} {last}" + (f" {extra + 1}" if extra else "")


FAKE_EMAIL_DOMAIN = "example.invalid"  # RFC 2606: can never be delivered


def fake_email(i: int) -> str:
    return f"person-{i + 1}@{FAKE_EMAIL_DOMAIN}"


# The fictional exchange the copy's made-up phone numbers use, and the only
# exchange the verification lets through (555-01xx numbers are reserved for
# fiction). A named setting so the tests can plant 555 numbers as stand-ins for
# real ones (the repository may hold only fictional numbers) and treat another
# exchange as the fictional one (owner 2026-12-01).
FICTIONAL_EXCHANGE = "555"


def fake_phone(i: int) -> str:
    return f"{AREA_CODES[(i // 100) % len(AREA_CODES)]}-{FICTIONAL_EXCHANGE}-01{i % 100:02d}"


def fake_street_name(i: int) -> str:
    name = f"{STREET_A[i % len(STREET_A)]} {STREET_B[(i // len(STREET_A)) % len(STREET_B)]}"
    extra = i // (len(STREET_A) * len(STREET_B))
    return name + (f" {extra + 1}" if extra else "")


def fake_town(i: int) -> str:
    return TOWNS[i % len(TOWNS)] + (f" {i // len(TOWNS) + 1}" if i >= len(TOWNS) else "")


def fake_zip(i: int) -> str:
    return f"00{i % 1000:03d}"


def fake_town_line(i: int) -> str:
    """A fictional "Town, ST 12345" line (the homes' shared town line)."""
    return f"{fake_town(i)}, PA {fake_zip(i)}"


def fake_address(i: int) -> str:
    return f"{100 + i} {fake_street_name(i)}\n{fake_town(i)}, PA {fake_zip(i)}"


def fake_org(i: int) -> str:
    return f"Test Vendor {i + 1:03d} LLC"


def placeholder(text: str) -> str:
    if not text:
        return text
    n = max(len(text), 8)
    out = (_LOREM * (n // len(_LOREM) + 1))[:n].rstrip()
    return out or "Masked."


_CODE_RE = re.compile(r"^[a-z][a-z0-9_.:/-]{0,79}$")
# No word at all: a small number, a year or an amount, a date or a time, a checksum or an id
# with a letter in it. More digits may be a policy, phone, tax, card or account number.
_NO_WORD_RE = re.compile(
    r"^(-?\d{1,3}|(19|20)\d{2}|-?\d{1,7}\.\d{2}"
    r"|(19|20)\d{2}-(0[1-9]|1[0-2])(-\d{2}([ t]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(z|[+-]\d{2}:\d{2})?)?)?"
    r"|\d{1,2}:\d{2}(:\d{2})?|(?=[\d-]*[a-f])[0-9a-f-]{16,64})$"
)
_CATEGORY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,59}$")
_CHOICES = frozenset({"yes", "no", "na", "n/a", "true", "false", "none", "unknown", "other"})
# The names the portal itself writes codes to: only there does a word in lower case stay
# (#560). Anywhere else "smith" is as much a name as "Smith", so it is replaced; a new name
# that carries a code belongs here (core/tests/test_catch_up_part34_core.py).
_CODE_KEYS = frozenset(
    {
        # Links and paths of the portal, exports and imports.
        *("agenda_link", "budget_link", "path", "format", "basis"),
        # What something is.
        *("kind", "key", "item", "fund", "account", "category_code", "tags", "tie"),
        # Approval rules and features waiting out a notice.
        *("setting", "level", "from", "feature", "mode"),
        # A resale certificate's choices, and an inspection's.
        *("area_gov_answer", "hazardous_answer", "termination_answer", "unit_conditions_answer"),
        "result",
        # A vendor's form, and an insurance policy read from its declarations.
        *("conflict", "entity_type", "tin_type", "vendor_type", "workers_comp_mode"),
        *("audit_type", "billing", "limit_basis", "new_or_renewal", "policy_type"),
        *("terrorism", "valuation"),
    }
)


def _json_item(key, value):
    if key == "tin_last4" and value:  # as VendorProfile.tin_last4: never the real digits
        return "0000"
    return _json_scrub(value, key)


def _told_apart(rows: list) -> list:
    """A list's written items (a checklist) stay different from each other:
    words of one length mask to one text, and an editor that drops repeats
    would then lose items (catch-up #315)."""
    seen = set()
    for n, row in enumerate(rows, 1):
        if isinstance(row, dict) and isinstance(row.get("text"), str) and row["text"]:
            if row["text"] in seen:
                row["text"] = f"{row['text']} {n}"
            seen.add(row["text"])
    return rows


def _json_scrub(value, key=None):
    """``key``: the name the value stands under; a list, or a form's answers by number,
    passes its own name on."""
    if isinstance(value, dict):
        return {k: _json_item(key if str(k).isdigit() else k, v) for k, v in value.items()}
    if isinstance(value, list):
        return _told_apart([_json_scrub(v, key) for v in value])
    if not isinstance(value, str) or not value:
        return value
    code = key in _CODE_KEYS and _CODE_RE.match(value)
    if key == "path" and value.startswith("documents/"):
        code = None  # an uploaded file's own name, in an audit export's list
    elif key == "category_code":  # as ledger.historic.package reads it: "5100" too
        code = _CATEGORY_RE.match(value)
    if code or value in _CHOICES or _NO_WORD_RE.match(value):
        return value
    return placeholder(value)


# --- File placeholders --------------------------------------------------------------------


def _pdf() -> bytes:
    body = (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>endobj\n"
    )
    stream = b"BT /F1 18 Tf 72 720 Td (Placeholder: test copy, no real document) Tj ET"
    body += b"4 0 obj<</Length %d>>stream\n%s\nendstream endobj\n" % (len(stream), stream)
    body += b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n"
    return body + b"trailer<</Root 1 0 R>>\n%%EOF\n"


_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360f8cfc0f01f0005000201e2b0a7b30000000049454e44ae426082"
)
_GIF = bytes.fromhex(
    "47494638396101000100800000ffffff00000021f90401000000002c00000000010001000002024401003b"
)
_JPEG = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb004300080606070605080707070909080a0c140d0c0b0b0c"
    "1912130f141d1a1f1e1d1a1c1c20242e2720222c231c1c2837292c30313434341f27393d38323c2e333432ffc0"
    "000b080001000101011100ffc4001f0000010501010101010100000000000000000102030405060708090a0bff"
    "c400b5100002010303020403050504040000017d01020300041105122131410613516107227114328191a10823"
    "42b1c11552d1f02433627282090a161718191a25262728292a3435363738393a434445464748494a535455565758"
    "595a636465666768696a737475767778797a838485868788898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3"
    "b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faff"
    "da0008010100003f00fbd3ffd9"
)


def extension(name: str) -> str:
    m = _EXT_RE.search(name or "")
    ext = m.group(1).lower() if m else ""
    return f".{ext}" if ext in _EXTS else ".bin"


def placeholder_bytes(ext: str) -> bytes:
    ext = ext.lower().lstrip(".")
    if ext == "pdf":
        return _pdf()
    if ext == "png":
        return _PNG
    if ext in ("jpg", "jpeg"):
        return _JPEG
    if ext == "gif":
        return _GIF
    if ext == "csv":
        return b"placeholder\ntest copy: no real data\n"
    return b"Placeholder for the test copy: the original file stays on production.\n"


def placeholder_name(table: str, pk, ext: str) -> str:
    return f"test-copy/{table}/{pk}{ext}"


# --- The run ------------------------------------------------------------------------------


@dataclass
class Report:
    database: str = ""
    dropped: dict[str, int] = field(default_factory=dict)
    rows: dict[str, int] = field(default_factory=dict)
    mapped: dict[str, int] = field(default_factory=dict)
    files: int = 0
    residual: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        return [
            f"Masked copy {self.database}: {sum(self.rows.values())} rows rewritten in "
            f"{len(self.rows)} tables, {sum(self.dropped.values())} rows dropped from "
            f"{len(self.dropped)} tables, {self.files} files replaced by placeholders.",
            "Fictional: " + ", ".join(f"{k} {v}" for k, v in sorted(self.mapped.items())),
            "Residual scan: nothing real left." if not self.residual else "Residual scan FAILED",
        ]


# "Refund at Stripe re_..." (ledger.services.online_refund_description).
_LETTER_ORDERS = re.compile(r"^letter_\w+( letter_\w+)+$")
_ONLINE_REFUND = re.compile(r"^(Refund at Stripe )(re_[A-Za-z0-9]{1,190})$")


class _Masker:
    def __init__(self, alias: str, salt: bytes):
        self.alias = alias
        self.salt = salt
        self.cursor = None
        self.maps: dict[str, dict[str, str]] = {}
        self.originals: set[str] = set()
        self.fakes: set[str] = set()

    # keyed hashes under the copy's salt
    def mac(self, value: str, label: str = "") -> str:
        return hmac.new(self.salt, f"{label}\x00{value}".encode(), hashlib.sha256).hexdigest()

    def _ref(self, raw: str) -> str:
        """A reference (Stripe id, check code) masked keeping its prefix: the
        same value gives the same masked id everywhere in one copy."""
        # "opening:" too, the portal's own word: the copy still knows which homes have their
        # carried-over balance (catch-up #440 SIR-504).
        if _LETTER_ORDERS.match(raw):  # a certified letter's two orders, as its tracking has them
            return " ".join(self._ref(order) for order in raw.split(" "))
        m = re.match(r"^([A-Za-z]{1,8}_|opening:)", raw)
        return (m.group(1) if m else "") + "masked" + self.mac(raw, "ref")[:20]

    def plan(self):
        for model in apps.get_models():
            if dropped(model) or not model._meta.managed:
                continue
            cols = [(f, classify(model, f)) for f in text_fields(model)]
            cols = [(f, c) for f, c in cols if c not in (None, F.KEEP)]
            if cols:
                yield model, cols

    # --- the distinct values, numbered under the salt
    def _distinct(self, model, fld):
        table, col = model._meta.db_table, fld.column
        self.cursor.execute(
            f'SELECT DISTINCT "{col}" FROM "{table}" WHERE "{col}" IS NOT NULL'  # noqa: S608  # nosec B608 - names from the models and catalog
        )
        return [r[0] for r in self.cursor.fetchall() if r[0] not in ("", None)]

    def gather(self):
        values: dict[str, set[str]] = {c: set() for c in (F.NAME, F.ORG, F.EMAIL, F.PHONE)}
        values.update(
            {"street": set(), F.ADDRESS: set(), F.CITY: set(), F.ZIP: set(), F.TOWN_LINE: set()}
        )
        for model, cols in self.plan():
            for fld, cat in cols:
                if cat not in MAPPED:
                    continue
                for raw in self._distinct(model, fld):
                    raw = str(raw)
                    if cat == F.CONTACT:
                        cat2 = F.EMAIL if "@" in raw else F.PHONE
                        values[cat2].add(_key(cat2, raw))
                        self.originals.add(raw.strip())
                    elif cat == F.STREET:
                        _, street = _split_street(raw)
                        if street:
                            values["street"].add(_key("street", street))
                            self.originals.add(street.strip())
                    else:
                        values[cat].add(_key(cat, raw))
                        if cat == F.ADDRESS:
                            self.originals.update(ln.strip() for ln in raw.splitlines())
                        elif cat not in (F.CITY, F.ZIP):
                            self.originals.add(raw.strip())
        makers = {
            F.NAME: fake_name,
            F.ORG: fake_org,
            F.EMAIL: fake_email,
            F.PHONE: fake_phone,
            "street": fake_street_name,
            F.ADDRESS: fake_address,
            F.CITY: fake_town,
            F.ZIP: fake_zip,
            F.TOWN_LINE: fake_town_line,
        }
        for cat, keys in values.items():
            ordered = sorted(keys, key=lambda k, c=cat: self.mac(k, c))
            self.maps[cat] = {k: makers[cat](i) for i, k in enumerate(ordered)}
            for fake in self.maps[cat].values():
                self.fakes.update(ln.strip() for ln in fake.splitlines())

    # --- one value
    def value(self, cat: str, raw, fld, pk):
        if raw is None:
            return None
        if cat == F.JSON_TEXT:
            return _json_scrub(raw)
        if cat == F.CLEAR:
            if isinstance(fld, models.JSONField):
                return {} if isinstance(raw, dict) else []
            if isinstance(fld, models.BinaryField):
                return b""
            return "" if not fld.null else None
        if cat == F.PASSWORD:
            # Every login, even one without a password yet, ends unusable.
            return "!" + secrets.token_urlsafe(30)[:39]
        raw = str(raw)
        if raw == "":
            return raw
        if cat in (F.NAME, F.ORG, F.EMAIL, F.PHONE, F.ADDRESS, F.CITY, F.ZIP, F.TOWN_LINE):
            out = self.maps[cat][_key(cat, raw)]
            if cat == F.ADDRESS and isinstance(fld, models.CharField):
                out = out.replace("\n", ", ")
        elif cat == F.CONTACT:
            cat2 = F.EMAIL if "@" in raw else F.PHONE
            out = self.maps[cat2][_key(cat2, raw)]
        elif cat == F.STREET:
            number, street = _split_street(raw)
            fake = self.maps["street"].get(_key("street", street), "") if street else ""
            out = f"{number} {fake}".strip() if number else fake
        elif cat == F.TEXT:
            refund = _ONLINE_REFUND.match(raw)
            # An online refund's system-written description names its Stripe refund,
            # which is how its receipt finds it (D-REFUND-RECEIPT): it gets the same
            # masked id as StripeEvent.stripe_id, never the real one.
            if refund:
                out = refund.group(1) + self._ref(refund.group(2))
            else:
                own = own_words(fld.model, fld) if fld is not None else None
                out = raw if raw == own else placeholder(raw)
        elif cat == F.REF:
            out = self._ref(raw)
        elif cat == F.HASH:
            out = re.sub(
                r"[0-9a-fA-F]{16,}|[A-Za-z0-9_-]{20,}",
                lambda m: self.mac(m.group(0), "hash")[: max(16, min(64, len(m.group(0))))],
                raw,
            )
            if out == raw:
                out = self.mac(raw, "hash")[: max(16, min(64, len(raw)))]
        elif cat == F.LAST4:
            out = "0000"
        elif cat == F.DEFAULT:
            out = default_value(fld.model, fld)
        else:  # pragma: no cover - every category is handled above
            raise MaskError(f"Unknown category {cat}")
        max_length = getattr(fld, "max_length", None)
        if max_length and isinstance(out, str) and len(out) > max_length:
            out = out[:max_length]
        return out

    # --- triggers: this table's own, off and back on
    def _triggers(self, table: str) -> list[str]:
        self.cursor.execute(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass "
            "AND NOT tgisinternal AND tgenabled <> 'D'",
            [f'"{table}"'],
        )
        return [r[0] for r in self.cursor.fetchall()]

    @contextlib.contextmanager
    def unguarded(self, table: str):
        names = self._triggers(table)
        for n in names:
            self.cursor.execute(f'ALTER TABLE "{table}" DISABLE TRIGGER "{n}"')
        try:
            yield
        finally:
            for n in names:
                self.cursor.execute(f'ALTER TABLE "{table}" ENABLE TRIGGER "{n}"')

    def drop(self, report: Report):
        for table in F.DROPPED_TABLES:
            self.cursor.execute("SELECT to_regclass(%s)", [f'"{table}"'])
            if self.cursor.fetchone()[0] is not None:
                with self.unguarded(table):
                    self.cursor.execute(f'DELETE FROM "{table}"')  # noqa: S608  # nosec B608 - a fixed table name
                    report.dropped[table] = self.cursor.rowcount
        for label in F.DROP_ORDER:
            model = apps.get_model(label)
            table = model._meta.db_table
            with self.unguarded(table):
                self.cursor.execute(f'DELETE FROM "{table}"')  # noqa: S608  # nosec B608 - names from the models and catalog
                report.dropped[label] = self.cursor.rowcount

    def rewrite(self, model, cols, report: Report):
        from psycopg.types.json import Jsonb

        table = model._meta.db_table
        pk = model._meta.pk.column
        names = [f.column for f, _ in cols]
        file_cats = {c for _, c in cols} & FILE_CATS
        size_col = None
        if file_cats:
            size = next((f for f in model._meta.concrete_fields if f.name == "size"), None)
            size_col = size.column if size is not None else None
        select = ", ".join(f'"{n}"' for n in names)
        self.cursor.execute(f'SELECT "{pk}", {select} FROM "{table}"')  # noqa: S608  # nosec B608 - names from the models and catalog
        rows = self.cursor.fetchall()
        updates = []
        for row in rows:
            key, values = row[0], list(row[1:])
            new = []
            ext = ""
            if file_cats:
                by_cat = {c: values[i] for i, (_, c) in enumerate(cols)}
                ext = (
                    extension(str(by_cat.get(F.FILE) or by_cat.get(F.FILE_KEEPNAME) or ""))
                    if (by_cat.get(F.FILE) or by_cat.get(F.FILE_KEEPNAME))
                    else extension(str(by_cat.get(F.FILENAME) or ""))
                )
            for (fld, cat), raw in zip(cols, values, strict=True):
                if cat == F.FILE:
                    v = placeholder_name(table, key, ext) if raw else raw
                elif cat == F.FILE_KEEPNAME:
                    v = raw
                elif cat == F.FILENAME:
                    v = f"placeholder-{key}{ext}" if raw else raw
                elif cat == F.FILE_SHA:
                    v = hashlib.sha256(placeholder_bytes(ext)).hexdigest() if raw else raw
                else:
                    v = self.value(cat, raw, fld, key)
                if isinstance(fld, models.JSONField) and v is not None:
                    v = Jsonb(v)
                new.append(v)
            if file_cats:
                report.files += 1
            extra = [len(placeholder_bytes(ext))] if size_col else []
            updates.append([*new, *extra, key])
        if not updates:
            return
        sets = [f'"{n}" = %s' for n in names]
        if size_col:
            sets.append(f'"{size_col}" = %s')
        sql = f'UPDATE "{table}" SET {", ".join(sets)} WHERE "{pk}" = %s'  # noqa: S608  # nosec B608 - names from the models and catalog
        with self.unguarded(table):
            self.cursor.executemany(sql, updates)
        report.rows[model._meta.label] = len(updates)

    def after(self):
        c = self.cursor
        # Nothing carried over may run on the test box.
        with self.unguarded("core_hosttask"):
            c.execute(
                "UPDATE core_hosttask SET state = 'refused', finished_at = now(), "
                "summary = 'Not run: carried in a masked test copy.' "
                "WHERE state IN ('requested', 'running', 'scheduled')"
            )
        c.execute(
            "UPDATE core_updatestatus SET state = 'idle', scheduled_for = NULL "
            "WHERE state IN ('requested', 'running', 'scheduled')"
        )
        # D-AUTOINSTALL: the test box starts with automatic installs off and no
        # release counted as tried (production's own attempts never block it).
        c.execute(
            "UPDATE core_updatestatus SET auto_install = false, auto_install_commit = '', "
            "auto_requested = false"
        )
        c.execute("DELETE FROM core_testcopystate")
        self.cancel_waiting_changes()
        self.reseal_board_letters()
        from ledger.models import BankConnection

        status = BankConnection._meta.get_field("status")
        choices = {v for v, _ in (status.choices or [])}
        if "disconnected" in choices:
            c.execute("UPDATE ledger_bankconnection SET status = 'disconnected'")

    def cancel_waiting_changes(self) -> None:
        """A change waiting out its notice belongs to the live portal, and the value it
        would set was just replaced: canceled here, so it never tries to take effect. A
        disposal of records (the kind with a request of its own) carries no such value."""
        from core import delayed
        from core.models import DelayedAction, DelayedActionEvent

        over = [
            DelayedActionEvent.Kind.CANCELLED,
            DelayedActionEvent.Kind.APPLIED,
            DelayedActionEvent.Kind.FAILED,
        ]
        waiting = DelayedAction.objects.using(self.alias).exclude(events__kind__in=over)
        for action in waiting:
            known = delayed._handlers().get(action.kind)  # a kind since retired has none
            if known is not None and known.on_cancel is not None:
                continue
            DelayedActionEvent.objects.using(self.alias).create(
                action=action,
                kind=DelayedActionEvent.Kind.CANCELLED,
                note="Not carried out: carried in a masked test copy.",
            )

    def reseal_board_letters(self) -> None:
        """A board letter's fingerprint is of its words, which were just replaced: made
        again, so the copy's agreements still match their letters (catch-up #443)."""
        import hashlib

        from core.scoping import system_access
        from documents.board_letters import canonical
        from documents.models import BoardLetterVersion

        with system_access("masked copy: board letters"):
            rows = [
                (hashlib.sha256(canonical(v).encode()).hexdigest(), v.pk)
                for v in BoardLetterVersion.objects.using(self.alias).all()
            ]
        table = BoardLetterVersion._meta.db_table
        with self.unguarded(table):
            self.cursor.executemany(
                f'UPDATE "{table}" SET sha256 = %s WHERE id = %s',  # noqa: S608  # nosec B608 - the model's own table
                rows,
            )

    def residual(self) -> list[str]:
        """Every table and column in the copy still holding a replaced value."""
        values = {
            v
            for v in self.originals
            if len(v) >= SCAN_MIN_LENGTH and v not in self.fakes and v.strip()
        }
        if not values:
            return []
        patterns = ["%" + re.sub(r"([\\%_])", r"\\\1", v) + "%" for v in sorted(values)]
        c = self.cursor
        c.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE' "
            "ORDER BY table_name"
        )
        found = []
        for (table,) in c.fetchall():
            c.execute(
                f'SELECT 1 FROM "{table}" t WHERE t::text ILIKE ANY(%s) LIMIT 1',  # noqa: S608  # nosec B608 - names from the models and catalog
                [patterns],
            )
            if c.fetchone() is None:
                continue
            c.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = %s "
                "ORDER BY ordinal_position",
                [table],
            )
            cols = [r[0] for r in c.fetchall()]
            hit = []
            for col in cols:
                c.execute(
                    f'SELECT 1 FROM "{table}" WHERE "{col}"::text ILIKE ANY(%s) LIMIT 1',  # noqa: S608  # nosec B608 - names from the models and catalog
                    [patterns],
                )
                if c.fetchone() is not None:
                    hit.append(col)
            found += [f"{table}.{col}" for col in hit] or [table]
        return found


# --- The verification: anything that still looks like real personal data ---------------

# An email address anywhere in a text column; its domain is captured.
EMAIL_PATTERN = r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+)"
# A North American phone number (area code, exchange, line) standing on its
# own; the exchange is captured. 555 is the fictional exchange.
PHONE_PATTERN = (
    r"(^|[^0-9A-Za-z_./:-])\(?([2-9][0-9]{2})\)?[-. ]?([0-9]{3})[-. ]([0-9]{4})($|[^0-9A-Za-z_-])"
)
TEXT_TYPES_SQL = ("character varying", "text", "jsonb", "json", "character")


def _text_columns(cursor) -> list[tuple[str, str]]:
    cursor.execute(
        "SELECT c.table_name, c.column_name FROM information_schema.columns c "
        "JOIN information_schema.tables t ON t.table_name = c.table_name "
        "AND t.table_schema = c.table_schema "
        "WHERE c.table_schema = current_schema() AND t.table_type = 'BASE TABLE' "
        "AND c.data_type = ANY(%s) ORDER BY c.table_name, c.ordinal_position",
        [list(TEXT_TYPES_SQL)],
    )
    return [(t, c) for t, c in cursor.fetchall()]


def pattern_leaks(cursor) -> list[str]:
    """Every column of the copy still holding something that looks like real
    personal data, whatever the classification said: an email address not at
    example.invalid, or a phone number whose exchange is not FICTIONAL_EXCHANGE (555). Names the
    table and column (and what was found), never the value."""
    found = []
    for table, col in _text_columns(cursor):
        cursor.execute(
            f"SELECT DISTINCT lower(m[1]) FROM (SELECT regexp_matches(\"{col}\"::text, %s, 'g') "  # noqa: S608  # nosec B608 - names from the catalog
            f'AS m FROM "{table}" WHERE "{col}"::text LIKE \'%%@%%\') s',
            [EMAIL_PATTERN],
        )
        if any(d != FAKE_EMAIL_DOMAIN for (d,) in cursor.fetchall()):
            found.append(f"{table}.{col} (email)")
        cursor.execute(
            f"SELECT DISTINCT m[3] FROM (SELECT regexp_matches(\"{col}\"::text, %s, 'g') "  # noqa: S608  # nosec B608 - names from the catalog
            f'AS m FROM "{table}" WHERE "{col}"::text ~ \'[0-9]{{3}}[-. ][0-9]{{4}}\') s',
            [PHONE_PATTERN],
        )
        if any(x != FICTIONAL_EXCHANGE for (x,) in cursor.fetchall()):
            found.append(f"{table}.{col} (phone)")
    return found


def verify(alias: str, *, originals=(), fakes=()) -> list[str]:
    """The verification step: the residual scan for the values the masker
    replaced (when it has them), then the pattern scan. Empty when clean."""
    check_target(alias)
    with connections[alias].cursor() as cursor:
        masker = _Masker(alias, b"")
        masker.cursor = cursor
        masker.originals = set(originals)
        masker.fakes = set(fakes)
        return masker.residual() + pattern_leaks(cursor)


def _split_street(raw: str) -> tuple[str, str]:
    m = re.match(r"^\s*(\d+[A-Za-z]?(?:-\d+)?)\s+(.+)$", raw or "")
    if m:
        return m.group(1), m.group(2).strip()
    return "", (raw or "").strip()


def mask(alias: str, *, salt: bytes | None = None) -> Report:
    """Mask the copy behind ``alias`` in place (see the module docstring).
    Raises MaskError, changing nothing, when the target is not a copy, when
    a field is not classified, or when the residual scan finds a real value."""
    name = check_target(alias)
    missing = unclassified()
    if missing:
        raise MaskError(
            "Refusing: these fields are not classified in core/maskcopy_fields.py: "
            + ", ".join(missing[:20])
        )
    report = Report(database=name)
    masker = _Masker(alias, salt if salt is not None else os.urandom(32))
    with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
        masker.cursor = cursor
        # Check deferred foreign keys as each statement runs: a table with
        # pending checks cannot have its triggers switched off and on.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        masker.gather()
        masker.drop(report)
        for model, cols in masker.plan():
            masker.rewrite(model, cols, report)
        masker.after()
        report.mapped = {k: len(v) for k, v in masker.maps.items()}
        report.residual = masker.residual() + pattern_leaks(cursor)
        if report.residual:
            raise MaskError(
                "Refusing: values from production, or what looks like real personal data, "
                "remain after masking in "
                + ", ".join(report.residual[:20])
                + ". Classify these columns in core/maskcopy_fields.py; nothing was sent."
            )
    return report


# --- The test box side: placeholder files -------------------------------------------------


def write_placeholders(storage=None) -> int:
    """On the test box after a load: write a placeholder file for every file
    the copy names (vendor files sealed with this box's own vendor key, as
    the portal expects). Returns how many were written."""
    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage

    from core.scoping import system_access

    storage = storage or default_storage
    written = 0
    with system_access("test copy placeholders"):
        for model in apps.get_models():
            if dropped(model) or getattr(model, "instance_type", None) is not None:
                continue
            for fld in model._meta.concrete_fields:
                if not isinstance(fld, models.FileField):
                    continue
                cat = classify(model, fld)
                for pk, name in model._base_manager.exclude(**{fld.name: ""}).values_list(
                    "pk", fld.name
                ):
                    if not name:
                        continue
                    data = placeholder_bytes(extension(name))
                    if cat == F.FILE_KEEPNAME:
                        data = _vendor_blob(model, pk, data)
                        if data is None:
                            continue
                    with contextlib.suppress(Exception):
                        storage.delete(name)
                    saved = storage.save(name, ContentFile(data))
                    if saved != name:
                        raise MaskError("The file store renamed a placeholder; stopping.")
                    written += 1
    return written


def _vendor_blob(model, pk, data: bytes):
    from operations import vendor_crypto

    if not vendor_crypto.configured():
        return None  # no key on this box yet: the file reads as missing
    storage_name = model._base_manager.filter(pk=pk).values_list("storage_name", flat=True).first()
    return vendor_crypto.encrypt(data, storage_name)
