"""Tamper-evident record chain for append-only tables (D-CHAIN).

Financial, decision, vote and audit records are append-only through the
model, a trigger and the runtime role's grants (``core.append_only``,
``core.db_roles``). Those stop the portal's own code; they do not stop the
database owner, a superuser or someone with root on the server rewriting
history. This module makes such a rewrite *detectable*:

* **Sealing** (the worker, hourly; ``seal_all``). Each append-only table is a
  chain. New rows are hashed, in key order, into the chain's running head:
  ``row = SHA-256(canonical row)``, ``head = SHA-256(previous head || row)``.
  Each step is an append-only ``ChainSeal`` (the key range or key list it
  covers, how many rows, the columns hashed, the previous and the new head).
  Tables with an increasing integer key are sealed by key range up to the
  highest key the *previous* run saw at least a settle time before
  (``ChainWatermark``), so a row whose transaction was still open then is
  never skipped; tables keyed otherwise (random UUIDs, a one-to-one key) are
  sealed by the list of keys not sealed yet. The first run seals nothing of
  a sequential table: it only takes the mark, and the next run (after the
  settle time) seals what was there (BUG-003).
* **Anchoring** (the worker, nightly, after a clean verification;
  ``anchor``). Every chain's head (table, step, last key, count, head hash)
  is kept in an append-only ``ChainAnchor`` and, where the off-site backup
  bucket is configured, written under its lock (``backups/record-chain/``):
  a rewrite that also recomputes the seals in the database no longer matches
  what is off-site. Hashes and counts only, never a value or a name.
* **Verification** (the worker, nightly, and ``manage.py
  verify_record_chain``; ``verify``). Every chain is recomputed from the rows
  and compared with its seals, the local anchors and every off-site anchor of
  this chain run. A changed, deleted or inserted row, a broken step or a
  missing tail is reported in operations words (table, step, counts); the
  result is an append-only ``ChainVerification``. A mismatch is audited, put
  on the incident timeline and emailed to the board and the sysadmins. It is
  never repaired automatically.

What it does not do: stop a rewrite (the triggers and grants do that for the
portal's own role), or tell a legitimate rewrite from an attack. The only
legitimate rewrites are the masked test copy (which drops the chain tables
and starts afresh), a demo reseed (an emptied database starts afresh) and a
restore from a backup (``start_record_chain`` starts a new run). Each new
run is announced to the board and the sysadmins. A migration that rewrites
rows of, or drops or renames a column of, an append-only table must be
followed by ``start_record_chain`` too (docs/claude/architecture.md).
"""

from __future__ import annotations

import datetime
import decimal
import hashlib
import ipaddress
import json
import logging
import secrets
import uuid
from dataclasses import dataclass, field

from django.db import connection, transaction
from django.utils import timezone
from psycopg import sql

from audit import actions as audit_actions

logger = logging.getLogger(__name__)

# The chain's own tables are not chained (a chain cannot seal itself): the
# seals are checked against the rows, and the anchors off-site against the
# seals.
OWN_TABLES = frozenset(
    {"core_chainepoch", "core_chainseal", "core_chainanchor", "core_chainverification"}
)
OFFSITE_FOLDER = "record-chain/"
ANCHOR_FORMAT = "hoa-record-chain-anchor/1"
# A sequential chain seals only rows its previous run saw at least this long
# ago (the job runs hourly; a transaction is never open this long).
SETTLE = datetime.timedelta(minutes=10)
# The settle time when a caller gives none (``settle=None``): every run waits
# at least this long, the first one too (BUG-003). Only a test passes zero.
MIN_SETTLE = datetime.timedelta(minutes=2)
NO_WAIT = datetime.timedelta(0)  # tests only: seal what is there
# Verification older than this fails the health check.
STALE_HOURS = 36
_MAX_PROBLEMS = 50

for _name, _text, _fields in [
    ("system.record_chain_started", "Record chain started (a new run)", ("reason",)),
    (
        "system.record_chain_mismatch",
        "Record chain verification found a mismatch",
        ("tables", "problems", "trigger"),
    ),
    (
        "system.record_chain_restarted_seen",
        "Record chain: a new run was noticed",
        ("reason",),
    ),
]:
    audit_actions.register(audit_actions.ActionSpec(_name, _text, frozenset(_fields)))


class ChainError(Exception):
    pass


# --- canonical form ---------------------------------------------------------------------


def _json_default(value):
    tagged = _tag(value)
    return tagged[1] if tagged[0] != "j" else tagged


def _tag(value) -> list:
    """A column value as [type tag, text or number]: the same value always
    gives the same form, and values of different types never collide."""
    if value is None:
        return ["n", None]
    if isinstance(value, bool):
        return ["b", value]
    if isinstance(value, int):
        return ["i", str(value)]
    if isinstance(value, str):
        return ["s", value]
    if isinstance(value, decimal.Decimal):
        return ["d", str(value)]
    if isinstance(value, float):
        return ["f", repr(value)]
    if isinstance(value, datetime.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(datetime.UTC)
        return ["t", value.isoformat()]
    if isinstance(value, datetime.date):
        return ["D", value.isoformat()]
    if isinstance(value, datetime.time):
        return ["T", value.isoformat()]
    if isinstance(value, datetime.timedelta):
        return ["I", str(value.total_seconds())]
    if isinstance(value, uuid.UUID):
        return ["u", str(value)]
    if isinstance(value, (bytes, bytearray, memoryview)):
        return ["x", bytes(value).hex()]
    if isinstance(value, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        return ["a", str(value)]
    if isinstance(value, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
        return ["a", str(value)]
    if isinstance(value, (dict, list, tuple)):
        return [
            "j",
            json.dumps(
                value,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                default=_json_default,
            ),
        ]
    return ["?", str(value)]


def row_hash(columns: list[str], values) -> bytes:
    """SHA-256 over a row's canonical form: [[column, tag, value], ...] in
    the seal's column order, as compact JSON in UTF-8."""
    form = [[c, *_tag(v)] for c, v in zip(columns, values, strict=True)]
    text = json.dumps(form, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).digest()


def step(head: str, digest: bytes) -> str:
    return hashlib.sha256(bytes.fromhex(head) + digest).hexdigest()


def genesis(epoch: str, table: str) -> str:
    return hashlib.sha256(f"hoa-record-chain:{epoch}:{table}".encode()).hexdigest()


# --- tables -----------------------------------------------------------------------------


@dataclass
class TableInfo:
    table: str
    pk: str
    sequential: bool
    columns: list[str]


def chained_tables() -> list[str]:
    """Every append-only table that exists here, apart from the chain's own."""
    from core.db_roles import append_only_tables

    wanted = sorted(append_only_tables() - OWN_TABLES)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
            " AND tablename = ANY(%s)",
            [wanted],
        )
        present = {row[0] for row in cursor.fetchall()}
    return [t for t in wanted if t in present]


def table_info(table: str) -> TableInfo:
    info = table_infos([table]).get(table)
    if info is None:
        raise ChainError(f"{table}: the table is missing")
    if isinstance(info, ChainError):
        raise info
    return info


def table_infos(tables: list[str]) -> dict[str, TableInfo | ChainError]:
    """Each table's key, columns and whether its key is sequential, in three
    catalog queries for all of them (0.125.1: one table at a time cost three
    queries per table, about 2 s an hour for the 384 chained tables, and most
    of the simulation's time). A missing table is left out; a table without a
    single-column primary key maps to its ChainError."""
    tables = list(dict.fromkeys(tables))
    if not tables:
        return {}
    columns: dict[str, list[str]] = {}
    keys: dict[str, list[str]] = {}
    kinds: dict[tuple[str, str], tuple] = {}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name, column_name, data_type, column_default, is_identity"
            " FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = ANY(%s)"
            " ORDER BY table_name, column_name",
            [tables],
        )
        for name, column, data_type, default, identity in cursor.fetchall():
            columns.setdefault(name, []).append(column)
            kinds[(name, column)] = (data_type, default, identity)
        cursor.execute(
            "SELECT c.relname, a.attname FROM pg_index i"
            " JOIN pg_class c ON c.oid = i.indrelid"
            " JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)"
            " WHERE c.relnamespace = current_schema()::regnamespace AND c.relname = ANY(%s)"
            " AND i.indisprimary ORDER BY c.relname, a.attname",
            [tables],
        )
        for name, column in cursor.fetchall():
            keys.setdefault(name, []).append(column)
    out: dict[str, TableInfo | ChainError] = {}
    for table in tables:
        if table not in columns:
            continue
        pk = keys.get(table) or []
        if len(pk) != 1:
            out[table] = ChainError(f"{table}: no single-column primary key")
            continue
        data_type, default, identity = kinds[(table, pk[0])]
        sequential = data_type in ("integer", "bigint", "smallint") and (
            identity == "YES" or str(default or "").startswith("nextval(")
        )
        out[table] = TableInfo(table, pk[0], sequential, columns[table])
    return out


def _select(info_table: str, pk: str, columns: list[str]) -> sql.Composed:
    return sql.SQL("SELECT {pk}, {cols} FROM {table}").format(
        pk=sql.Identifier(pk),
        cols=sql.SQL(", ").join(sql.Identifier(c) for c in columns),
        table=sql.Identifier(info_table),
    )


# --- epochs -----------------------------------------------------------------------------


def current_epoch():
    from core.models import ChainEpoch

    return ChainEpoch.objects.order_by("-id").first()


def start_epoch(reason: str = "first", *, actor=None):
    """Start a new chain run. Audited; the nightly job emails the board and
    the sysadmins when it sees the change (``notice_new_epoch``)."""
    from audit.services import record_event
    from core.locks import lock
    from core.models import ChainEpoch

    reason = (reason or "first")[:24]
    with transaction.atomic():
        lock("core_chainepoch", 1)
        if reason == "first":
            existing = current_epoch()
            if existing is not None:
                return existing
        epoch = ChainEpoch.objects.create(epoch=secrets.token_hex(16), reason=reason)
        record_event("system.record_chain_started", actor=actor, metadata={"reason": reason})
    return epoch


# --- sealing ----------------------------------------------------------------------------


def _seq_bounds(info: TableInfo, epoch: str, last, *, settle, now) -> tuple[int, int]:
    """(start, upto): seal keys in (start, upto]. Moves the watermark."""
    from core.models import ChainWatermark

    start = last.to_pk if last is not None and last.to_pk is not None else 0
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL("SELECT max({pk}) FROM {table}").format(
                pk=sql.Identifier(info.pk), table=sql.Identifier(info.table)
            )
        )
        highest = cursor.fetchone()[0] or 0
    mark = ChainWatermark.objects.filter(epoch=epoch, chain=info.table).first()
    if settle is None:
        settle = MIN_SETTLE
    if settle <= NO_WAIT:
        upto = highest  # tests only
    elif mark is None:
        # The first look (the first run too, BUG-003): seal nothing yet, take
        # the mark; a key a transaction still open now holds is sealed later.
        upto = start
    elif now - mark.observed_at >= settle:
        upto = max(start, mark.observed_max)
    else:
        return start, start  # seen too recently: wait, and keep the mark's age
    ChainWatermark.objects.update_or_create(
        epoch=epoch, chain=info.table, defaults={"observed_max": highest, "observed_at": now}
    )
    return start, min(upto, highest)


def _sealed_keys(epoch: str, table: str) -> set[str]:
    from core.models import ChainSeal

    keys: set[str] = set()
    for pks in ChainSeal.objects.filter(epoch=epoch, chain=table).values_list("pks", flat=True):
        keys.update(pks or [])
    return keys


def seal_table(table: str, epoch: str, *, settle=SETTLE, now=None, info=None) -> int:
    """Seal one table's new rows as one step. Returns the rows sealed.
    ``info``: the table's TableInfo when the caller has it (seal_all reads every
    table's in one go); read here otherwise."""
    from core.locks import lock
    from core.models import ChainSeal

    now = now or timezone.now()
    with transaction.atomic():
        lock("core_chainseal", table)
        if info is None:
            info = table_info(table)
        last = ChainSeal.objects.filter(epoch=epoch, chain=table).order_by("-seq").first()
        head = last.head if last is not None else genesis(epoch, table)
        query = _select(table, info.pk, info.columns)
        if info.sequential:
            start, upto = _seq_bounds(info, epoch, last, settle=settle, now=now)
            if upto <= start:
                return 0
            query = sql.SQL("{q} WHERE {pk} > %s AND {pk} <= %s ORDER BY {pk}").format(
                q=query, pk=sql.Identifier(info.pk)
            )
            params = [start, upto]
            pks: list[str] = []
        else:
            sealed = _sealed_keys(epoch, table)
            with connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL("SELECT {pk}::text FROM {table} ORDER BY {pk}").format(
                        pk=sql.Identifier(info.pk), table=sql.Identifier(table)
                    )
                )
                pks = [row[0] for row in cursor.fetchall() if row[0] not in sealed]
            if not pks:
                return 0
            start = upto = None
            query = sql.SQL("{q} WHERE {pk}::text = ANY(%s) ORDER BY {pk}").format(
                q=query, pk=sql.Identifier(info.pk)
            )
            params = [pks]
        count = 0
        prev = head
        with connection.cursor() as cursor:
            cursor.execute(query, params)
            for row in cursor.fetchall():
                head = step(head, row_hash(info.columns, row[1:]))
                count += 1
        if count == 0:
            return 0
        ChainSeal.objects.create(
            epoch=epoch,
            chain=table,
            seq=(last.seq + 1) if last is not None else 1,
            mode=ChainSeal.MODE_SEQ if info.sequential else ChainSeal.MODE_SET,
            from_pk=start,
            to_pk=upto,
            pks=pks,
            row_count=count,
            total=(last.total if last is not None else 0) + count,
            columns=info.columns,
            prev_head=prev,
            head=head,
            sealed_at=now,
        )
    return count


def _idle_tables(epoch: str, infos: dict) -> set[str]:
    """The sequential chains with nothing to do this run: no key above the
    last seal's, and a watermark that already saw that same highest key. For
    those seal_table would only refresh the watermark's time, and an older
    watermark only lets a later run seal sooner what it has already waited
    for (``ChainWatermark``: changing it only delays sealing), so the run
    skips them; three queries in all, not five per table (0.125.1)."""
    from core.models import ChainSeal, ChainWatermark

    seq = sorted(t for t, i in infos.items() if isinstance(i, TableInfo) and i.sequential)
    if not seq:
        return set()
    last = dict(
        ChainSeal.objects.filter(epoch=epoch, chain__in=seq)
        .order_by("chain", "-seq")
        .distinct("chain")
        .values_list("chain", "to_pk")
    )
    marks = dict(
        ChainWatermark.objects.filter(epoch=epoch, chain__in=seq).values_list(
            "chain", "observed_max"
        )
    )
    query = sql.SQL(" UNION ALL ").join(
        sql.SQL("SELECT {name}, max({pk}) FROM {table}").format(
            name=sql.Literal(t), pk=sql.Identifier(infos[t].pk), table=sql.Identifier(t)
        )
        for t in seq
    )
    with connection.cursor() as cursor:
        cursor.execute(query)
        highest = {name: value or 0 for name, value in cursor.fetchall()}
    return {t for t in seq if t in marks and (last.get(t) or 0) == marks[t] == highest.get(t, -1)}


def seal_all(*, settle=SETTLE, tables=None, now=None) -> dict:
    """Seal every chain's new rows. Returns {"epoch", "tables", "rows"}."""
    epoch = current_epoch() or start_epoch("first")
    rows = sealed = 0
    tables = list(tables) if tables is not None else chained_tables()
    infos = table_infos(tables)
    idle = _idle_tables(epoch.epoch, infos)
    for table in tables:
        if table in idle:
            continue
        try:
            info = infos.get(table)
            if info is None:
                raise ChainError(f"{table}: the table is missing")
            if isinstance(info, ChainError):
                raise info
            n = seal_table(table, epoch.epoch, settle=settle, now=now, info=info)
        except ChainError as exc:
            logger.warning("record_chain.not_sealed", extra={"table": table, "why": str(exc)})
            continue
        rows += n
        sealed += 1 if n else 0
    return {"epoch": epoch.epoch, "tables": sealed, "rows": rows}


# --- anchors ----------------------------------------------------------------------------


def heads(epoch: str) -> list[dict]:
    """Each chain's newest step: table, step, last key (sequential chains),
    total rows sealed and head hash."""
    from core.models import ChainSeal

    out = []
    latest: dict[str, ChainSeal] = {}
    for seal in ChainSeal.objects.filter(epoch=epoch).order_by("chain", "seq"):
        latest[seal.chain] = seal
    for chain, seal in sorted(latest.items()):
        out.append(
            {
                "table": chain,
                "seq": seal.seq,
                "to_pk": seal.to_pk,
                "total": seal.total,
                "head": seal.head,
            }
        )
    return out


def _anchor_body(epoch: str, written_at, chains: list[dict]) -> bytes:
    doc = {
        "format": ANCHOR_FORMAT,
        "epoch": epoch,
        "written_at": written_at.astimezone(datetime.UTC).isoformat(),
        "chains": chains,
    }
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


def _offsite_prefix(epoch: str) -> str:
    from core import offsite

    return f"{offsite.PREFIX}{OFFSITE_FOLDER}{epoch}/"


def anchor(*, now=None):
    """Keep every chain's head here and, where configured, off-site under
    the bucket's lock. Returns the ``ChainAnchor``."""
    from core import offsite
    from core.models import ChainAnchor

    epoch = current_epoch()
    if epoch is None:
        raise ChainError("Nothing is sealed yet.")
    now = now or timezone.now()
    chains = heads(epoch.epoch)
    body = _anchor_body(epoch.epoch, now, chains)
    digest = hashlib.sha256(body).hexdigest()
    key, state = "", "not configured"
    if offsite.configured():
        key = (
            f"{_offsite_prefix(epoch.epoch)}"
            f"{now.astimezone(datetime.UTC).strftime('%Y-%m-%dT%H%M%S.%fZ')}.json"
        )
        try:
            client = offsite._client()
            client.put_object(
                Bucket=offsite.bucket(), Key=key, Body=body, ContentType="application/json"
            )
            state = "written"
        except Exception as exc:  # the code only, never a message or a key
            state = f"failed ({offsite._code(exc)})"[:60]
            key = ""
    return ChainAnchor.objects.create(
        epoch=epoch.epoch,
        written_at=now,
        chains=chains,
        digest=digest,
        offsite_key=key,
        offsite_state=state,
    )


def offsite_anchors(epoch: str) -> list[dict]:
    """Every anchor of this chain run in the off-site bucket, oldest first
    (parsed; one that does not parse is reported as such)."""
    from core import offsite

    client = offsite._reader()
    prefix = _offsite_prefix(epoch)
    keys = []
    try:
        for page in client.get_paginator("list_objects_v2").paginate(
            Bucket=offsite.bucket(), Prefix=prefix
        ):
            keys.extend(obj["Key"] for obj in page.get("Contents", []))
    except Exception as exc:
        raise offsite.OffsiteError(f"Off-site listing failed: {offsite._code(exc)}") from exc
    out = []
    for key in sorted(keys):
        try:
            body = client.get_object(Bucket=offsite.bucket(), Key=key)["Body"].read(2_000_000)
            doc = json.loads(body)
            if doc.get("format") != ANCHOR_FORMAT or doc.get("epoch") != epoch:
                raise ValueError("format")
            out.append({"name": key[len(prefix) :], "chains": list(doc.get("chains") or [])})
        except offsite.OffsiteError:
            raise
        except Exception as exc:
            if getattr(exc, "response", None):
                raise offsite.OffsiteError(
                    f"Off-site download failed: {offsite._code(exc)}"
                ) from exc
            out.append({"name": key[len(prefix) :], "chains": None})
    return out


def other_offsite_runs(epoch: str) -> list[str]:
    """Chain runs other than this one with anchors in the off-site bucket."""
    from core import offsite

    client = offsite._reader()
    prefix = f"{offsite.PREFIX}{OFFSITE_FOLDER}"
    try:
        found = client.list_objects_v2(Bucket=offsite.bucket(), Prefix=prefix, Delimiter="/")
    except Exception as exc:
        raise offsite.OffsiteError(f"Off-site listing failed: {offsite._code(exc)}") from exc
    runs = [p["Prefix"][len(prefix) :].strip("/") for p in found.get("CommonPrefixes", [])]
    return sorted(r for r in runs if r and r != epoch)


# --- verification -----------------------------------------------------------------------


@dataclass
class Report:
    epoch: str = ""
    ok: bool = True
    chains: int = 0
    rows: int = 0
    offsite: str = "not configured"
    problems: list[str] = field(default_factory=list)

    def problem(self, text: str) -> None:
        self.ok = False
        if len(self.problems) < _MAX_PROBLEMS:
            self.problems.append(text[:300])


def _verify_links(report: Report, epoch: str, table: str, seals: list) -> None:
    prev_head, total, prev_to = genesis(epoch, table), 0, None
    for i, seal in enumerate(seals, start=1):
        if seal.seq != i:
            report.problem(f"{table}: step {i} is missing (found step {seal.seq})")
            return
        if seal.prev_head != prev_head:
            report.problem(f"{table}: step {seal.seq} does not follow from step {seal.seq - 1}")
        if seal.mode == "seq" and prev_to is not None and seal.from_pk != prev_to:
            report.problem(f"{table}: step {seal.seq} does not start where step {i - 1} ended")
        total += seal.row_count
        if seal.total != total:
            report.problem(f"{table}: step {seal.seq} has the wrong running count")
        prev_head, prev_to = seal.head, seal.to_pk


def _verify_rows(report: Report, table: str, seals: list) -> None:
    try:
        info = table_info(table)
    except ChainError as exc:
        report.problem(str(exc))
        return
    present = set(info.columns)
    wanted = sorted({c for s in seals for c in s.columns})
    missing = [c for c in wanted if c not in present]
    if missing:
        report.problem(
            f"{table}: {len(missing)} sealed column(s) no longer exist; its records cannot be "
            "checked (a schema change needs a new chain run)"
        )
        return
    index = {c: i for i, c in enumerate(wanted)}
    seq = [s for s in seals if s.mode == "seq"]
    if seq:
        query = sql.SQL("{q} WHERE {pk} > %s AND {pk} <= %s ORDER BY {pk}").format(
            q=_select(table, info.pk, wanted), pk=sql.Identifier(info.pk)
        )
        bounds = [seq[0].from_pk or 0, seq[-1].to_pk or 0]
        with transaction.atomic():
            cursor = connection.connection.cursor(name=f"chain_{secrets.token_hex(4)}")
            cursor.itersize = 2000
            try:
                cursor.execute(query.as_string(connection.connection), bounds)
                rows = iter(cursor)
                pending = next(rows, None)
                for seal in seq:
                    head, count = seal.prev_head, 0
                    cols = list(seal.columns)
                    picks = [index[c] + 1 for c in cols]
                    while pending is not None and pending[0] <= seal.to_pk:
                        if pending[0] > (seal.from_pk or 0):
                            head = step(head, row_hash(cols, [pending[i] for i in picks]))
                            count += 1
                        pending = next(rows, None)
                    report.rows += count
                    _compare(report, table, seal, count, head)
            finally:
                cursor.close()
    for seal in (s for s in seals if s.mode == "set"):
        cols = list(seal.columns)
        query = sql.SQL("{q} WHERE {pk}::text = ANY(%s) ORDER BY {pk}").format(
            q=_select(table, info.pk, cols), pk=sql.Identifier(info.pk)
        )
        head, count = seal.prev_head, 0
        with connection.cursor() as cursor:
            cursor.execute(query, [list(seal.pks)])
            for row in cursor.fetchall():
                head = step(head, row_hash(cols, row[1:]))
                count += 1
        report.rows += count
        _compare(report, table, seal, count, head)


def _compare(report: Report, table: str, seal, count: int, head: str) -> None:
    if count < seal.row_count:
        report.problem(
            f"{table}: step {seal.seq}: {seal.row_count - count} sealed record(s) are gone"
        )
    elif count > seal.row_count:
        report.problem(
            f"{table}: step {seal.seq}: {count - seal.row_count} record(s) were added "
            "among sealed ones"
        )
    elif head != seal.head:
        report.problem(f"{table}: step {seal.seq}: a sealed record was changed")


def _compare_anchor(report: Report, label: str, chains, by_table: dict) -> None:
    if chains is None:
        report.problem(f"{label}: the anchor could not be read")
        return
    for entry in chains:
        table = str(entry.get("table", ""))[:80]
        seals = by_table.get(table, [])
        seq = entry.get("seq")
        match = next((s for s in seals if s.seq == seq), None)
        if match is None:
            report.problem(
                f"{table}: step {seq} in {label} is missing here (records sealed before it "
                "are gone; expected only after a restore from a backup)"
            )
        elif match.head != entry.get("head") or match.total != entry.get("total"):
            report.problem(f"{table}: step {seq} differs from {label}")


def verify(*, tables=None, use_offsite: bool = True) -> Report:
    """Recompute every chain of the current run and compare (see the module
    docstring). Read-only: never repairs anything."""
    from core import offsite
    from core.models import ChainAnchor, ChainSeal

    report = Report()
    epoch = current_epoch()
    if epoch is None:
        report.offsite = "nothing sealed yet"
        return report
    report.epoch = epoch.epoch
    by_table: dict[str, list] = {}
    seals = ChainSeal.objects.filter(epoch=epoch.epoch).order_by("chain", "seq")
    if tables is not None:
        seals = seals.filter(chain__in=list(tables))
    for seal in seals:
        by_table.setdefault(seal.chain, []).append(seal)
    for table, chain_seals in sorted(by_table.items()):
        report.chains += 1
        _verify_links(report, epoch.epoch, table, chain_seals)
        _verify_rows(report, table, chain_seals)
    local = ChainAnchor.objects.filter(epoch=epoch.epoch).order_by("-written_at", "-id").first()
    if local is not None:
        chains = [c for c in local.chains if tables is None or c.get("table") in tables]
        _compare_anchor(report, f"the anchor of {local.written_at:%Y-%m-%d}", chains, by_table)
    if use_offsite and offsite.configured():
        try:
            found = offsite_anchors(epoch.epoch)
        except offsite.OffsiteError as exc:
            report.offsite = f"failed ({str(exc)[-40:]})"[:60]
            report.problem("The off-site anchors could not be read: " + str(exc)[:120])
        else:
            for item in found:
                chains = item["chains"]
                if chains is not None and tables is not None:
                    chains = [c for c in chains if c.get("table") in tables]
                _compare_anchor(report, f"the off-site anchor {item['name']}", chains, by_table)
            report.offsite = f"compared with {len(found)}" if found else "none yet"
    return report


# --- the nightly job and alerts ---------------------------------------------------------


def _recipients() -> list[str]:
    from core.incidents import _recipients

    return _recipients()


def _email(subject: str, lines: list[str]) -> None:
    from django.conf import settings
    from django.urls import reverse

    from comms.notify import mail_board

    body = (
        "\n".join(lines)
        + "\n\nNothing was repaired automatically. Follow the incident response procedure "
        "in the runbook. The details are on System administration:\n"
        f"{settings.PORTAL_BASE_URL}{reverse('sysadmin_area', args=['health'])}"
        "#record-chain\n\n-- \n"
        f"{settings.SITE_NAME}"
    )
    emails = _recipients()
    transaction.on_commit(lambda: mail_board(emails, subject=subject, body=body, urgent=True))


def record(report: Report, trigger: str):
    """Keep the result; on a mismatch: audit, incident timeline, email."""
    from audit.services import record_event
    from core import ops_timeline
    from core.models import ChainVerification, OpsEventKind

    with transaction.atomic():
        result = ChainVerification.objects.create(
            epoch=report.epoch,
            ok=report.ok,
            chains=report.chains,
            rows=report.rows,
            offsite=report.offsite[:60],
            problems=report.problems,
            trigger=trigger[:12],
        )
        if not report.ok:
            tables = sorted({p.split(":", 1)[0] for p in report.problems})
            record_event(
                "system.record_chain_mismatch",
                outcome="failure",
                metadata={
                    "tables": ", ".join(tables)[:500],
                    "problems": len(report.problems),
                    "trigger": trigger,
                },
            )
            _email(
                "Records integrity check found a mismatch",
                [
                    "The nightly check of the portal's append-only records (money, votes, "
                    "decisions and the audit log) found records that no longer match their "
                    "seals or the off-site anchors:",
                    "",
                    *[f"  - {p}" for p in report.problems[:20]],
                ],
            )
    if not report.ok:
        ops_timeline.record(
            OpsEventKind.HEALTH,
            f"Records integrity: mismatch found ({len(report.problems)} problem(s))",
            key="record_chain",
            state="problem",
        )
    return result


def notice_new_epoch() -> bool:
    """Email the board and the sysadmins once when the chain's run changed
    since the last verification (a restore, a reseed, or someone starting a
    new run to hide a rewrite). Returns whether it did."""
    from audit.services import record_event
    from core import offsite, ops_timeline
    from core.models import ChainVerification, OpsEventKind

    epoch = current_epoch()
    if epoch is None:
        return False
    last = ChainVerification.objects.exclude(epoch="").order_by("-ran_at", "-id").first()
    if last is not None:
        if last.epoch == epoch.epoch:
            return False
    else:
        # A database without any earlier result (new, reseeded, or with the
        # chain's tables emptied): announced when the off-site bucket holds
        # anchors of another run.
        if not offsite.configured():
            return False
        try:
            if not other_offsite_runs(epoch.epoch):
                return False
        except offsite.OffsiteError:
            return False
    with transaction.atomic():
        record_event("system.record_chain_restarted_seen", metadata={"reason": epoch.reason})
        _email(
            "Records integrity: the chain started again",
            [
                f"The records chain started a new run on {epoch.started_at:%Y-%m-%d %H:%M} UTC "
                f"(reason: {epoch.reason}). Records from before it are no longer compared "
                "with the earlier seals and off-site anchors.",
                "",
                "This is expected after a restore from a backup or a demo data reload. If "
                "neither happened, treat it as a possible attempt to hide changed records.",
            ],
        )
    ops_timeline.record(
        OpsEventKind.HEALTH,
        f"Records integrity: a new chain run started ({epoch.reason})",
        key="record_chain",
        state="info",
    )
    return True


def nightly(*, now=None):
    """Seal, notice a new run, verify, and anchor only a clean result."""
    seal_all(now=now)
    notice_new_epoch()
    report = verify()
    result = record(report, "nightly")
    if report.ok:
        anchor(now=now)
    return result


def check_new_run(trigger: str = "restart"):
    """0.89.0 (owner on the dev site): right after a new run starts (Server
    tasks, Start a new records integrity run, or a restore) and its records
    are sealed, verify it at once, so System status and the health check show
    the new run's result instead of the last mismatch until the night's
    check. The board and the sysadmins are told of the new run first, as the
    nightly check would (``notice_new_epoch``); a real mismatch in the new
    run is recorded and emailed like any other. Returns the
    ``ChainVerification``, or None when the check could not run (the card
    then says the next check confirms the new run, ``overview``)."""
    try:
        notice_new_epoch()
        # A run just started has no off-site anchors to compare with, and the
        # container a restore uses can't open the bucket (#729).
        report = verify(use_offsite=False)
        report.offsite = "not compared yet"
        return record(report, trigger)
    except Exception:  # the new run stands; the nightly check verifies it
        logger.warning("record_chain.new_run_check_failed", exc_info=True)
        return None


def _superseded(last, epoch) -> bool:
    """A verification from before the current run started: it describes the
    old run, not the records as they are sealed now."""
    return bool(last is not None and epoch is not None and last.ran_at < epoch.started_at)


# --- System status ----------------------------------------------------------------------


def overview() -> dict:
    """The System status card: the last verification and the last anchor."""
    from core.models import ChainAnchor, ChainVerification

    last = ChainVerification.objects.order_by("-ran_at", "-id").first()
    anchor_row = ChainAnchor.objects.order_by("-written_at", "-id").first()
    # 0.89.0: a result from before the current run started is not shown as
    # current: the card says the new run started and the next check confirms it.
    epoch = current_epoch()
    if _superseded(last, epoch):
        return {
            "last": None,
            "anchor": anchor_row,
            # Security review C-4: a new run never checked within the stale
            # window is stale too, and a failure before it stays on the card.
            "stale": timezone.now() - epoch.started_at > datetime.timedelta(hours=STALE_HOURS),
            "expected": [],
            "new_run": epoch,
            "before_run": last if not last.ok else None,
        }
    stale = last is not None and (
        timezone.now() - last.ran_at > datetime.timedelta(hours=STALE_HOURS)
    )
    # 0.88.0: a mismatch whose every problem is a column a known migration
    # dropped (core.chain_restarts.KNOWN) is that schema change, not a
    # rewrite; the card says so and links to the new run (never repaired).
    from core import chain_restarts

    expected = (
        chain_restarts.expected_mismatch(list(last.problems or []))
        if last is not None and not last.ok
        else []
    )
    return {
        "last": last,
        "anchor": anchor_row,
        "stale": stale,
        "expected": expected,
        "new_run": None,
        "before_run": None,
    }


def health():
    """(ok, detail) for core.health: fails on a mismatch or when the
    nightly verification has not run for a day and a half."""
    from core.models import ChainVerification

    last = ChainVerification.objects.order_by("-ran_at", "-id").first()
    stale_or_failed = last is not None and (
        not last.ok or timezone.now() - last.ran_at > datetime.timedelta(hours=STALE_HOURS)
    )
    # The run is read only when it can change the answer (a failed or stale
    # result), so a healthy dashboard pays no extra query.
    epoch = current_epoch() if stale_or_failed else None
    if _superseded(last, epoch):
        started = timezone.localtime(epoch.started_at).strftime("%b %-d, %-I:%M %p")
        if timezone.now() - epoch.started_at > datetime.timedelta(hours=STALE_HOURS):
            # Security review C-4: never checked since: the alarm comes back.
            return False, (
                f"A new records integrity run started {started} and has not been checked "
                "since: check the background worker."
            )
        return True, f"A new records integrity run started {started}; the next check confirms it."
    if last is None:
        return True, "Not verified yet: the first check runs tonight."
    when = timezone.localtime(last.ran_at).strftime("%b %-d, %-I:%M %p")
    if not last.ok:
        return False, (
            f"Mismatch found {when} ({len(last.problems)} problem(s)). Nothing was repaired: "
            "see Records integrity below and the incident procedure."
        )
    if timezone.now() - last.ran_at > datetime.timedelta(hours=STALE_HOURS):
        return False, f"Not verified since {when}: check the background worker."
    return True, f"Verified {when}: {last.chains} tables, {last.rows} records match."
