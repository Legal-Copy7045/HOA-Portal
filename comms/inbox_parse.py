"""Reading one inbound email safely (association inbox, part 1, 0.70.0).

Every message is hostile input. The standard library's ``email`` package
parses it; nothing is executed or fetched:

* the text is kept as plain text: the text/plain part when there is one,
  otherwise the HTML with every tag removed (scripts, styles and images
  dropped; a link becomes its words and its address as plain text, never a
  clickable link; a remote image is never fetched, so no tracking pixel
  fires); control and direction-changing characters are removed;
* the quoted earlier message and the signature are trimmed where they can be
  found (``trim``);
* attachments are listed with their bytes (at most ``MAX_ATTACHMENTS``,
  ``MAX_ATTACHMENT_BYTES`` in all); the caller checks types and scans them;
* the receiving server's verdict is read from the topmost
  Authentication-Results header only (wherever it sits among Received lines),
  and only when its authserv-id is the mail provider's, or for Microsoft 365
  its own form with Exchange Online's stamps (``auth_result``); a sender's
  own forged header lower down never counts;
* automatic replies, out-of-office messages and bounces are recognized
  (``noise``); S/MIME and PGP encrypted mail is kept unopened.
"""

from __future__ import annotations

import email
import email.policy
import email.utils
import hashlib
import hmac
import re
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser

from django.conf import settings

MAX_TEXT = 20000  # characters of plain text kept
MAX_SUBJECT = 300
MAX_NAME = 200
MAX_PARTS = 200  # MIME parts walked
MAX_DEPTH = 20  # parts inside parts
MAX_LEFT_OUT = 50  # files over the limit, named on the email's page
MAX_ATTACHMENTS = 20
MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024  # in all, per email (spec: 15 MB per email)
MAX_HTML = 2 * 1024 * 1024  # characters of text and HTML read, in all

ATTACHMENTS_ONLY = "(attachments only)"
EMAIL_ATTACHED = "(Another email was attached. The board can open it with the original email.)"
ENCRYPTED = "Encrypted: open in your mail program."
TOO_LARGE = "This email was too large to import. Open it in your mail program."

_ADDRESS_RE = re.compile(
    r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+$"
)
MAX_ADDRESS = 254  # RFC 5321: the longest usable address (and the column's size)
_MSGID_RE = re.compile(r"<([^<>\s]{1,250})>")
# Characters never kept: controls (but newline and tab) and the bidi and
# zero-width ones that make text read differently from what it is.
_STRIP = dict.fromkeys(
    (
        *range(0x200B, 0x2010),  # zero-width and left/right marks
        *range(0x202A, 0x202F),  # embeddings and overrides
        *range(0x2066, 0x206A),  # isolates
        0xFEFF,
    )
)


@dataclass
class Attachment:
    filename: str
    content_type: str
    data: bytes


@dataclass
class Auth:
    checked: bool
    detail: str = ""  # e.g. "spf=pass dkim=pass dmarc=pass"


@dataclass
class Parsed:
    message_id: str = ""
    references: list[str] = field(default_factory=list)  # In-Reply-To first, then References
    sender_address: str = ""
    sender_name: str = ""
    recipients: list[str] = field(default_factory=list)  # Delivered-To, X-Original-To, To, Cc
    subject: str = ""
    date: object = None  # aware datetime or None
    text: str = ""
    attachments: list[Attachment] = field(default_factory=list)
    attachments_dropped: int = 0  # over the count or size limit
    # Their names (at most ``MAX_LEFT_OUT``, no contents), so the page can say so.
    left_out: list[Attachment] = field(default_factory=list)
    encrypted: bool = False
    noise: str = ""  # "", "auto_reply", "bounce"
    auth: Auth = field(default_factory=lambda: Auth(False))
    test_token: str = ""  # X-Portal-Inbox-Test: the connection test's own message
    too_large: bool = False
    # 0.77.0: the HTML part's links as (words shown, address), for the
    # phishing check only (``inbox_phishing``); never stored as they are.
    links: list[tuple[str, str]] = field(default_factory=list)
    # D-EMAIL-DOC: the whole text of a forwarded email. ``text`` stops where
    # the earlier message starts, which in a forward is what was sent on.
    forwarded: str = ""

    @property
    def sender_domain(self) -> str:
        return self.sender_address.rpartition("@")[2]


# --- Small text helpers ----------------------------------------------------------------------


def clean_text(value: str) -> str:
    """No control characters (but newline and tab), no direction-changing or
    zero-width characters, normalized line ends."""
    value = (value or "").replace("\r\n", "\n").replace("\r", "\n").translate(_STRIP)
    return "".join(ch for ch in value if ch in "\n\t" or unicodedata.category(ch)[0] != "C")


def one_line(value, limit: int) -> str:
    text = clean_text(str(value or "")).replace("\n", " ").replace("\t", " ")
    return re.sub(r"\s+", " ", text).strip()[:limit]


def normalize_address(value: str) -> str:
    """A usable address, else "". An over-long one (more than 254 characters
    in all, or a domain label over 63) is no usable sender: the email is
    still kept, held as unmatched."""
    value = (value or "").strip().strip("<>").strip().lower()
    if len(value) > MAX_ADDRESS:
        return ""
    return value if _ADDRESS_RE.match(value) else ""


def dedupe_key(message_id: str, raw: bytes) -> str:
    """Keyed hash of the Message-ID (or of the raw bytes when it has none)."""
    key = (getattr(settings, "AUDIT_HASH_KEY", "") or settings.SECRET_KEY) + "|inbox-dedupe"
    basis = ("id:" + message_id.lower()).encode() if message_id else b"raw:" + raw
    return hmac.new(key.encode(), basis, hashlib.sha256).hexdigest()


# --- HTML to plain text ----------------------------------------------------------------------


class _Text(HTMLParser):
    """Tags removed, scripts and styles dropped, images dropped, links
    written as their words and address in plain text."""

    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "hr"}
    SKIP = {"script", "style", "head", "title", "noscript", "template", "svg", "object", "iframe"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.href: list[str] = []
        self.quote = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
            return
        if tag in self.BLOCK:
            self.out.append("\n")
        if tag == "blockquote":
            self.quote += 1
        if tag == "a":
            href = dict(attrs).get("href") or ""
            self.href.append(href if href.lower().startswith(("http://", "https://")) else "")

    def handle_startendtag(self, tag, attrs):
        if tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if tag == "a" and self.href:
            href = self.href.pop()
            if href:
                self.out.append(f" ({href})")
        if tag == "blockquote":
            self.quote = max(0, self.quote - 1)
        if tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if self.skip:
            return
        if self.quote:
            data = "\n".join("> " + line for line in data.split("\n"))
        self.out.append(data)

    def text(self) -> str:
        text = "".join(self.out)
        text = re.sub(r"[ \t\xa0]+", " ", text)
        text = re.sub(r" *\n *", "\n", text)
        return re.sub(r"\n{3,}", "\n\n", text).strip()


MAX_LINKS = 200
MAX_LINK_TEXT = 200
MAX_LINK_HREF = 2048


class _Links(HTMLParser):
    """Each link's shown words and address (0.77.0, the phishing check). At
    most ``MAX_LINKS`` links; words and address cut to their limits."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.open: list[list] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = (dict(attrs).get("href") or "").strip()[:MAX_LINK_HREF]
            self.open.append([href, []])

    def handle_endtag(self, tag):
        if tag == "a" and self.open:
            href, words = self.open.pop()
            if href and len(self.links) < MAX_LINKS:
                text = re.sub(r"\s+", " ", "".join(words)).strip()[:MAX_LINK_TEXT]
                self.links.append((clean_text(text), href))

    def handle_data(self, data):
        if self.open:
            words = self.open[-1][1]
            if sum(len(w) for w in words) < MAX_LINK_TEXT:
                words.append(data)


def html_links(markup: str) -> list[tuple[str, str]]:
    """The links of an HTML part as (words shown, address); never raises."""
    parser = _Links()
    try:
        parser.feed((markup or "")[:MAX_HTML])
        parser.close()
    except Exception:  # malformed markup: the links read so far
        return parser.links[:MAX_LINKS]
    return parser.links[:MAX_LINKS]


def html_to_text(markup: str) -> str:
    parser = _Text()
    try:
        parser.feed(markup[:MAX_HTML])
        parser.close()
    except Exception:  # malformed markup: what was read so far
        return parser.text()
    return parser.text()


# --- Quote and signature trimming ------------------------------------------------------------

_QUOTE_HEADS = [
    re.compile(r"^\s*On .{0,300}wrote:\s*$", re.I),
    re.compile(r"^\s*On .{0,200}$", re.I),  # "On Tue, ..." wrapped before "wrote:"
    re.compile(r"^\s*-{2,}\s*Original Message\s*-{2,}\s*$", re.I),
    re.compile(r"^\s*-{2,}\s*Forwarded message\s*-{2,}\s*$", re.I),
    re.compile(r"^\s*_{10,}\s*$"),
    re.compile(r"^\s*From:\s.+$", re.I),
    re.compile(r"^\s*Le .{0,200}a écrit\s*:\s*$", re.I),
    re.compile(r"^\s*Am .{0,200}schrieb .{0,200}:\s*$", re.I),
]
_SIGNATURE_HEADS = [
    re.compile(r"^-- ?$"),
    re.compile(r"^\s*Sent from my \w+", re.I),
    re.compile(r"^\s*Sent from (Outlook|Mail|Yahoo Mail|Gmail)", re.I),
    re.compile(r"^\s*Get Outlook for", re.I),
]


def _quote_start(lines: list[str]) -> int | None:
    for i, line in enumerate(lines):
        pattern = next((p for p in _QUOTE_HEADS if p.match(line)), None)
        if pattern is None:
            continue
        if pattern is _QUOTE_HEADS[1]:
            # "On ..." counts only when "wrote:" closes it within two lines.
            joined = " ".join(lines[i : i + 3])
            if not re.search(r"\bwrote:\s*$", joined.strip(), re.I) and "wrote:" not in joined:
                continue
        if pattern is _QUOTE_HEADS[5]:
            # An Outlook header block: "From:" followed by Sent/To/Subject.
            following = " ".join(lines[i + 1 : i + 5]).lower()
            if not any(k in following for k in ("sent:", "date:", "to:", "subject:")):
                continue
        return i
    return None


# How ``thread_people.outside_email`` closes, and a reply address with its code, which is one
# person's own and never shows on a conversation.
_PORTAL_CLOSING = re.compile(
    r"^(?:To answer, reply to this email\.|To stop emails from this )", re.I
)
_REPLY_CODE = re.compile(
    r"(?:mailto:)?[\w.-]+\+[a-km-np-z2-9]{12}@[\w.-]+(?:\?subject=STOP)?", re.I
)
CODE_LEFT_OUT = "(reply address left out)"
QUOTE_CONTEXT = 3  # quoted lines kept above an answer written under them


def _answers_below(lines: list[str]) -> list[str]:
    """What the sender wrote between or under the lines they quote ("> ..."),
    each answer with the last few quoted lines it answers (#688). Nothing when
    the quote isn't marked line by line: there its words can't be told from
    the sender's."""
    body = [line for line in lines if line.strip()]
    if not body or not body[0].lstrip().startswith(">"):
        return []
    out: list[str] = []
    quoted: list[str] = []
    for line in lines:
        if any(p.match(line) for p in _SIGNATURE_HEADS):
            break
        if line.lstrip().startswith(">"):
            quoted.append(line)
            continue
        if line.strip() and quoted:
            # Not the quoted email's own signature and footer ("> -- " and what follows).
            words = [q.strip(" >\t") for q in quoted]
            ends = words.index("--") if "--" in words else len(words)
            # Nor the portal's own closing lines: they hold the person's private reply address.
            ends = next((i for i, w in enumerate(words[:ends]) if _PORTAL_CLOSING.match(w)), ends)
            asked = [q for q, said in zip(quoted[:ends], words, strict=False) if said]
            out += ["", *asked[-QUOTE_CONTEXT:]]
            quoted = []
        out.append(line)
    return out if any(x.strip() and not x.lstrip().startswith(">") for x in out) else []


def trim(text: str) -> str:
    """The new words of a reply: the quoted earlier message and the
    signature cut off where they can be found. Answers written between or
    under the quoted lines are kept. If trimming would leave nothing, the
    text is kept whole."""
    lines = text.split("\n")
    cut = _quote_start(lines)
    answers: list[str] = []
    if cut is not None:
        head = cut
        # "On ... wrote:" may be wrapped over a few lines.
        while head < len(lines) and head < cut + 3 and not lines[head].lstrip().startswith(">"):
            head += 1
        answers = _answers_below(lines[head:])
        lines = lines[:cut]
    # Trailing quoted lines ("> ...") and blank lines.
    while lines and (not lines[-1].strip() or lines[-1].lstrip().startswith(">")):
        lines.pop()
    for i, line in enumerate(lines):
        if any(p.match(line) for p in _SIGNATURE_HEADS):
            lines = lines[:i]
            break
    trimmed = "\n".join([*lines, *answers]).strip()
    trimmed = re.sub(r"\n{3,}", "\n\n", trimmed)
    return _REPLY_CODE.sub(CODE_LEFT_OUT, trimmed or text.strip())


_FORWARD_HEAD = re.compile(
    r"^\s*(?:-{2,}\s*Forwarded message\s*-{2,}|Begin forwarded message:)\s*$", re.I
)
_FORWARD_SUBJECT = re.compile(r"^\s*(?:fwd?|fw)\s*:", re.I)


def forwarded_text(text: str, subject: str) -> str:
    """The whole of a forwarded email, or "" when it isn't one. Gmail and
    Apple Mail say so on a line of their own; Outlook only in the subject,
    above the same "From: ... Subject: ..." block a reply has."""
    lines = text.split("\n")
    head = next((i for i, line in enumerate(lines) if _FORWARD_HEAD.match(line)), None)
    start = _quote_start(lines)
    if head is None or (start is not None and start < head):
        # A forward further down is part of what a reply quotes.
        if start is None or not _FORWARD_SUBJECT.match(subject or ""):
            return ""
        head = start
    # Apple Mail puts "> " in front of every line it sends on.
    lines[head + 1 :] = [re.sub(r"^\s*> ?", "", line) for line in lines[head + 1 :]]
    return "\n".join(lines).strip()


# --- Authentication-Results (RFC 8601) -------------------------------------------------------

_RESULT_RE = re.compile(r"\b(spf|dkim|dmarc)\s*=\s*([a-z]+)([^;]*)", re.I)
_PROP_RE = re.compile(
    r"\b(header\.from|header\.d|header\.i|smtp\.mailfrom)\s*=\s*([^\s;()]+)", re.I
)


def strip_comments(value: str) -> str:
    """RFC 8601 / RFC 5322 comments removed: parenthesised text, possibly
    nested, with backslash escapes. A comment never counts as a result or a
    property, and a ";" inside one never splits the header. An unclosed
    comment runs to the end."""
    out, depth, escaped = [], 0, False
    for ch in value:
        if depth:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if not depth:
                    out.append(" ")
            continue
        if ch == "(":
            depth = 1
            continue
        out.append(ch)
    return "".join(out)


def _aligned(domain: str, sender_domain: str) -> bool:
    domain = domain.lstrip("@").rpartition("@")[2].strip(".").lower()
    return bool(domain) and (sender_domain == domain or sender_domain.endswith("." + domain))


# The Microsoft 365 form: Exchange Online writes its Authentication-Results
# with no authserv-id, so it is trusted by Exchange's own stamps instead
# (``auth_result``). A configured INBOX_AUTHSERV_ID never takes this value
# unless typed exactly.
MICROSOFT_365 = "microsoft-365:no-authserv-id"
_GOOGLE_IMAP = "imap.gmail.com"
_GOOGLE_AUTHSERV = "mx.google.com"
_MS_HOSTS = ("outlook.office365.com", "outlook.office.com", "outlook.com")
_MS_SOURCE_RE = re.compile(r"^[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})*\.outlook\.com$")
_NO_AUTHSERV_RE = re.compile(r"^(spf|dkim|dmarc|arc|compauth)\s*=", re.I)

# auth_detail values that are not a provider's words (and their plain words).
NO_RESULT = "no result"
NOT_PROVIDER = "result not from the mail server"
# 0.86.0 security review L3: more than one From header, or more than one
# address in it: whose mail it is cannot be told, so it is never checked.
SEVERAL_SENDERS = "more than one sender"
REASON_NOT_FOUND = "Your mail provider's check was not found"
REASON_NOT_PROVIDER = "The check was not from your mail provider"
REASON_FAILED = "The sender's domain failed its check"
REASON_SEVERAL = "It names more than one sender"


def authserv_for(imap_host: str, configured: str = "") -> str:
    """Whose Authentication-Results to trust: the configured id; else the
    known provider default for the IMAP host (Gmail and Google Workspace:
    mx.google.com; Microsoft 365: its own form without an authserv-id); else
    the IMAP host (its domain is matched, ``trusted_authserv``)."""
    configured = (configured or "").strip().lower().rstrip(".")
    if configured:
        return configured
    host = (imap_host or "").strip().lower().rstrip(".")
    if host == _GOOGLE_IMAP:
        return _GOOGLE_AUTHSERV
    if host in _MS_HOSTS or host.endswith(".outlook.com"):
        return MICROSOFT_365
    return host


def several_senders(msg) -> bool:
    """More than one From header, or more than one address in From."""
    try:
        values = msg.get_all("From") or []
        if len(values) > 1:
            return True
        found = [a for _n, a in email.utils.getaddresses([str(v) for v in values]) if a]
    except Exception:  # an unreadable From counts as several: never checked
        return True
    return len(found) > 1


def auth_reason(detail: str) -> str:
    """Why an email was not checked, in plain words, from its auth_detail."""
    detail = (detail or "").strip().lower()
    if not detail or detail == NO_RESULT:
        return REASON_NOT_FOUND
    if detail == NOT_PROVIDER:
        return REASON_NOT_PROVIDER
    if detail == SEVERAL_SENDERS:
        return REASON_SEVERAL
    return REASON_FAILED


def _looks_public_suffix(name: str) -> bool:
    """Whether ``name`` is a public suffix (``co.uk``, ``com.au``, ``github.io``),
    from the Public Suffix List (0.77.0, owner 2026-12-05; before that a
    shape rule: two letters under at most three). Such a name is never
    trusted as a base: ``mail.example.co.uk`` trusts only ``*.example.co.uk``.
    A real short domain (``abc.de``) is now a base like any other."""
    from comms import domains

    return domains.is_public_suffix(name)


def _trusted_base(trusted: str) -> str:
    """The domain whose names are trusted along with ``trusted`` itself: its
    parent (the name without its first label), never a single label and never
    a public suffix (``_looks_public_suffix``); "" when there is none (only
    the exact name is trusted)."""
    labels = trusted.split(".")
    if len(labels) < 3:
        return ""
    base = ".".join(labels[1:])
    return "" if _looks_public_suffix(base) else base


# A provider whose receiving servers stamp under a second domain of its own
# (seen on a real message, owner 2026-12-04: Hostinger's IMAP server is
# imap.hostinger.com but its inbound servers write Authentication-Results as
# de-fra-smtpin3.hostinger.io). Only names under these exact domains count.
_PROVIDER_ALSO = {"hostinger.com": ("hostinger.io",)}


def _under(name: str, domain: str) -> bool:
    return name == domain or name.endswith("." + domain)


def trusted_authserv(authserv: str, trusted: str) -> bool:
    """The header's authserv-id is the receiving server's: exactly the trusted
    name, or a name under its parent domain (``_trusted_base``: mx.google.com
    trusts *.google.com, imap.hostinger.com trusts *.hostinger.com and, as
    Hostinger's inbound servers stamp there, *.hostinger.io; but
    mail.example.co.uk trusts only *.example.co.uk and example.co.uk only
    itself)."""
    authserv = authserv.strip().lower().rstrip(".")
    trusted = trusted.strip().lower().rstrip(".")
    if not authserv or not trusted or trusted == MICROSOFT_365:
        return False
    if authserv == trusted:
        return True
    base = _trusted_base(trusted)
    if not base:
        return False
    return _under(authserv, base) or any(_under(authserv, d) for d in _PROVIDER_ALSO.get(base, ()))


def _microsoft_stamped(msg) -> bool:
    """Exchange Online's own stamps: its header firewall removes every
    X-MS-Exchange-Organization-* header that arrives with internet mail and
    then adds AuthAs ("Anonymous" for internet mail, after which it always
    adds its Authentication-Results on top) and AuthSource (the Exchange
    Online server, a name under outlook.com). Both must be present; only the
    topmost of each counts."""
    auth_as = str(msg.get("X-MS-Exchange-Organization-AuthAs") or "").strip().lower()
    source = str(msg.get("X-MS-Exchange-Organization-AuthSource") or "").strip().lower()
    return auth_as == "anonymous" and bool(_MS_SOURCE_RE.match(source.rstrip(".")))


# Providers known to stamp every inbound message with their own
# Authentication-Results (so their header is always the topmost one).
_ALWAYS_STAMPS = (_GOOGLE_AUTHSERV, MICROSOFT_365)


def _stamps_every_message(trusted: str, provider_stamps: bool) -> bool:
    """Whether the topmost Authentication-Results may sit below Received
    lines: only when the provider is known to stamp every inbound message
    (Gmail, Microsoft 365) or its connection test came back carrying the
    provider's own header (``provider_stamps``). Otherwise a provider that
    adds no header of its own would leave a sender's forged one on top, so
    only headers above the first Received line count (RFC 8601 section 5)."""
    return provider_stamps or (trusted or "").strip().lower() in _ALWAYS_STAMPS


def _above_first_received(msg) -> list:
    headers = []
    for name, value in msg.items():
        lowered = name.lower()
        if lowered == "received":
            break
        if lowered == "authentication-results":
            headers.append(value)
    return headers


def auth_result(msg, sender_domain: str, trusted: str, *, provider_stamps: bool = False) -> Auth:
    """The receiving server's verdict. Only the topmost Authentication-Results
    header counts. For a provider that stamps every message (Gmail, Microsoft
    365, or one whose connection test came back with its own header:
    ``_stamps_every_message``) it may sit anywhere among Received lines: the
    receiving provider adds its verdict above every header that came with the
    message (Gmail and Microsoft 365 then add Received lines of their own
    internal hops above it). For any other provider only a header above the
    first Received line counts, so a sender's forged header on a message the
    provider did not stamp never does. It counts only when its authserv-id is the mail server's
    (``trusted``); when the topmost is not, the email is not checked (a lower
    one is never used). Microsoft 365 writes no authserv-id: with the
    ``MICROSOFT_365`` rule the topmost header must be in that form and the
    message must carry Exchange Online's own stamps (``_microsoft_stamped``).
    Checked when DMARC passed and names the From domain (``header.from``,
    aligned with it; a pass without it is not checked), or (no DMARC result)
    when DKIM passed for a signature aligned with the From domain and SPF
    passed. Comments are removed first."""
    if _stamps_every_message(trusted, provider_stamps):
        headers = [v for n, v in msg.items() if n.lower() == "authentication-results"]
    else:
        headers = _above_first_received(msg)
    if not headers or not sender_domain:
        return Auth(False, NO_RESULT)
    top = strip_comments(one_line(str(headers[0]), 1000))
    first = top.split(";", 1)[0].strip()
    if (trusted or "").strip().lower() == MICROSOFT_365:
        if not (first and _NO_AUTHSERV_RE.match(first) and _microsoft_stamped(msg)):
            return Auth(False, NOT_PROVIDER)
    else:
        authserv = first.split()[0] if first else ""
        if _NO_AUTHSERV_RE.match(authserv) or not trusted_authserv(authserv, trusted):
            return Auth(False, NOT_PROVIDER)
    results: dict[str, list[tuple[str, dict]]] = {}
    for method, verdict, rest in _RESULT_RE.findall(top):
        props = {k.lower(): v for k, v in _PROP_RE.findall(rest)}
        results.setdefault(method.lower(), []).append((verdict.lower(), props))
    words = " ".join(f"{m}={results[m][0][0]}" for m in ("spf", "dkim", "dmarc") if m in results)
    words = words or "no spf, dkim or dmarc result"
    dmarc = results.get("dmarc", [])
    if any(v == "pass" for v, _ in dmarc):
        for verdict, props in dmarc:
            if verdict == "pass":
                hfrom = props.get("header.from", "")
                if hfrom and _aligned(hfrom, sender_domain):
                    return Auth(True, words[:120])
        return Auth(False, words[:120])
    if dmarc and any(v in ("fail", "quarantine", "reject") for v, _ in dmarc):
        return Auth(False, words[:120])
    dkim_ok = any(
        v == "pass" and _aligned(p.get("header.d") or p.get("header.i", ""), sender_domain)
        for v, p in results.get("dkim", [])
    )
    spf_ok = any(v == "pass" for v, _ in results.get("spf", []))
    return Auth(dkim_ok and spf_ok, words[:120])


# --- Noise -----------------------------------------------------------------------------------

_AUTO_SUBJECTS = re.compile(
    r"^\s*(auto(matic)?[ -]?(reply|response)|out of (the )?office|autoreply|auto:|"
    r"away from (my|the) office|vacation reply|abwesenheit|réponse automatique)",
    re.I,
)
_BOUNCE_SENDERS = ("mailer-daemon@", "postmaster@")


def noise_of(msg, sender: str, subject: str) -> str:
    ctype = (msg.get_content_type() or "").lower()
    report = (msg.get_param("report-type") or "").lower() if ctype == "multipart/report" else ""
    if report in ("delivery-status", "disposition-notification") or sender.startswith(
        _BOUNCE_SENDERS
    ):
        return "bounce"
    if (msg.get("Return-Path") or "").strip() == "<>":
        return "bounce"
    auto = (msg.get("Auto-Submitted") or "").strip().lower()
    if auto and auto != "no":
        return "auto_reply"
    if msg.get("X-Autoreply") or msg.get("X-Autorespond") or msg.get("X-Auto-Reply"):
        return "auto_reply"
    if (msg.get("Precedence") or "").strip().lower() in ("auto_reply", "bulk", "junk"):
        return "auto_reply"
    if (msg.get("X-Auto-Response-Suppress") or "").strip().lower() in ("all", "oof") and (
        _AUTO_SUBJECTS.match(subject)
    ):
        return "auto_reply"
    if _AUTO_SUBJECTS.match(subject):
        return "auto_reply"
    return ""


# --- The whole message -----------------------------------------------------------------------


def _addresses(values) -> list[str]:
    out = []
    for _name, addr in email.utils.getaddresses([str(v) for v in values or []]):
        found = normalize_address(addr)
        if found and found not in out:
            out.append(found)
    return out


def _message_ids(value) -> list[str]:
    return [m.lower() for m in _MSGID_RE.findall(str(value or ""))][:50]


def _decoded(part) -> str:
    try:
        content = part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        content = payload.decode("utf-8", errors="replace")
    return content if isinstance(content, str) else ""


def _filename(part) -> str:
    try:
        name = part.get_filename() or ""
    except Exception:
        name = ""
    return one_line(name, 200)


def _is_encrypted(msg) -> bool:
    ctype = (msg.get_content_type() or "").lower()
    if ctype == "multipart/encrypted":
        return True
    if ctype in ("application/pkcs7-mime", "application/x-pkcs7-mime"):
        return (msg.get_param("smime-type") or "enveloped-data").lower() != "signed-data"
    return False


def _parts(msg):
    """Every part of the email in order, as (part, whether it belongs to an
    email that is attached to this one)."""
    waiting = [(msg, False)]
    seen = 0
    while waiting and seen < MAX_PARTS:
        part, attached = waiting.pop()
        seen += 1
        yield part, attached
        if part.is_multipart():
            inside = attached or part.get_content_maintype() == "message"
            waiting += [(child, inside) for child in reversed(part.get_payload())]


def _is_words(part) -> str:
    """ "text/plain" or "text/html" for a part of the message's own text, ""
    for anything else (a file, a signature, a calendar)."""
    ctype = (part.get_content_type() or "").lower()
    if ctype not in ("text/plain", "text/html"):
        return ""
    if (part.get_content_disposition() or "").lower() == "attachment" or _filename(part):
        return ""
    return ctype


def _words(part, budget: list[int], depth: int = 0) -> str:
    """The message's own words: every text part in order (words after a photo
    placed in the message too), the first version that has any where the email
    offers several, and nothing from an email that is attached (#688). ``budget``: how
    many characters may still be read, shared by all the parts."""
    if depth > MAX_DEPTH:
        return ""
    if not part.is_multipart():
        kind = _is_words(part)
        if not kind:
            return ""
        text = _decoded(part)[: max(budget[0], 0)]
        budget[0] -= len(text)
        return clean_text(html_to_text(text) if kind == "text/html" else text).strip()
    if part.get_content_maintype() == "message":
        return ""
    found = (_words(child, budget, depth + 1) for child in part.get_payload()[:MAX_PARTS])
    if part.get_content_type() == "multipart/alternative":
        return next((words for words in found if words), "")
    return "\n\n".join(words for words in found if words)


def _attached_emails(msg, budget: list[int]) -> str:
    """The words of the emails attached to this one, each under who it is from
    and its subject: shown with new mail in the Inbox, never as the sender's."""
    out = []
    for part, attached in _parts(msg):
        if attached or part.get_content_type() != "message/rfc822":
            continue
        inner = part.get_payload()
        if not isinstance(inner, list) or not inner:
            continue
        try:
            who, about = one_line(inner[0].get("From"), 200), one_line(inner[0].get("Subject"), 200)
        except Exception:  # malformed headers: its words still show
            who, about = "", ""
        out.append(f"---------- Attached email ----------\nFrom: {who}\nSubject: {about}\n")
        out.append(_words(inner[0], budget))
    return "\n".join(out).strip()


def parse(
    raw: bytes,
    *,
    trusted_authserv_id: str = "",
    headers_only: bool = False,
    provider_stamps: bool = False,
) -> Parsed:
    """``raw``: the RFC 822 bytes (or only the header when ``headers_only``:
    a message too large to import). ``provider_stamps``: the connection test
    showed the provider adds its own Authentication-Results (``auth_result``).
    Never raises for a malformed message."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    out = Parsed()
    try:
        name, addr = email.utils.parseaddr(str(msg.get("From") or ""))
    except Exception:
        name, addr = "", ""
    out.sender_address = normalize_address(addr)
    out.sender_name = one_line(name, MAX_NAME)
    ids = _message_ids(msg.get("Message-ID"))
    out.message_id = ids[0] if ids else ""
    refs = _message_ids(msg.get("In-Reply-To")) + _message_ids(msg.get("References"))
    out.references = list(dict.fromkeys(refs))
    out.recipients = _addresses(
        (msg.get_all("Delivered-To") or [])
        + (msg.get_all("X-Original-To") or [])
        + (msg.get_all("Envelope-To") or [])
        + (msg.get_all("To") or [])
        + (msg.get_all("Cc") or [])
    )
    out.subject = one_line(msg.get("Subject"), MAX_SUBJECT)
    try:
        out.date = email.utils.parsedate_to_datetime(str(msg.get("Date") or "")) or None
        if out.date is not None and out.date.tzinfo is None:
            out.date = None
    except (TypeError, ValueError, IndexError):
        out.date = None
    out.test_token = one_line(msg.get("X-Portal-Inbox-Test"), 40)
    out.noise = noise_of(msg, out.sender_address, out.subject)
    # The connection test's own email (its token is checked by the reader;
    # one with a wrong token is dropped unread) is read wherever the provider
    # put its header: it is the evidence ``provider_stamps`` comes from.
    out.auth = auth_result(
        msg,
        out.sender_domain,
        trusted_authserv_id,
        provider_stamps=provider_stamps or bool(out.test_token),
    )
    if several_senders(msg):
        out.auth = Auth(False, SEVERAL_SENDERS)
    if headers_only:
        out.too_large = True
        out.text = TOO_LARGE
        return out
    if _is_encrypted(msg):
        out.encrypted = True
        out.text = ENCRYPTED
        return out
    markup = ""
    total = 0
    own_files = 0  # not those inside an attached email
    for part, attached in _parts(msg):
        if part.is_multipart():
            continue
        ctype = (part.get_content_type() or "").lower()
        disposition = (part.get_content_disposition() or "").lower()
        filename = _filename(part)
        if ctype in (
            "application/pkcs7-signature",
            "application/x-pkcs7-signature",
            "application/pgp-signature",
        ):
            continue
        if _is_words(part):
            if ctype == "text/html":  # an attached email's links are checked too
                markup += _decoded(part)[: MAX_HTML - len(markup)]
            continue
        if disposition == "attachment" or filename or not ctype.startswith("text/"):
            if ctype.startswith("multipart/") or ctype == "message/delivery-status":
                continue
            data = part.get_payload(decode=True) or b""
            if not data:
                continue
            own_files += not attached
            if len(out.attachments) >= MAX_ATTACHMENTS or total + len(data) > MAX_ATTACHMENT_BYTES:
                out.attachments_dropped += 1
                if len(out.left_out) < MAX_LEFT_OUT:
                    out.left_out.append(Attachment(filename or "attachment", ctype[:100], b""))
                continue
            total += len(data)
            out.attachments.append(Attachment(filename or "attachment", ctype[:100], data))
    try:
        budget = [MAX_HTML]
        text, others = _words(msg, budget), _attached_emails(msg, budget)
    except Exception:  # a structure Python's parser can't walk: what a person sees is the original
        text, others = "", ""
    if markup:
        out.links = html_links(markup)
    if "-----BEGIN PGP MESSAGE-----" in text:
        out.encrypted = True
        out.text = ENCRYPTED
        return out
    out.forwarded = forwarded_text(text, out.subject)
    if others:  # new mail that sends another email on as an attachment
        out.forwarded = f"{out.forwarded or trim(text)}\n\n{others}"
    # Staff may file it on a conversation: no private reply address there either.
    out.forwarded = _REPLY_CODE.sub(CODE_LEFT_OUT, out.forwarded)[:MAX_TEXT].strip()
    text = trim(text)[:MAX_TEXT].strip()
    if text and others:
        text = f"{text}\n\n{EMAIL_ATTACHED}"
    if not text and others and not own_files:
        text = EMAIL_ATTACHED
    if not text and (out.attachments or out.attachments_dropped):
        text = ATTACHMENTS_ONLY
    out.text = text
    return out
