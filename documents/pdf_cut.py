"""The first pages of an untrusted PDF, cut in a process of its own (D-ADD-DOC).

``first_pages`` runs this file as a separate Python with a processor, memory
and time limit, one at a time, like ``operations/pdf_text.py``. A page is
rebuilt from what draws it alone (``KEEP``): its links are left out, because
a link would bring the page it points to along, and so are pictures, patterns
and masks the page never draws (a file can keep one list of them for all its
pages). The child imports nothing of the portal.
"""

from __future__ import annotations

import io
import logging
import re
import subprocess  # nosec B404 - one fixed command, no shell
import sys
import threading

SECONDS = 15
MEMORY = 384 * 1024 * 1024
SHORT_ENOUGH = 10  # the child's exit code: send the file as it is
KEEP = ("/Type", "/Contents", "/Resources", "/MediaBox", "/CropBox", "/Rotate", "/UserUnit")
# The lists a file can share between its pages. Masks (/ExtGState)
# and some fonts are drawings too.
SHARED = ("/XObject", "/Pattern", "/ExtGState", "/Font")
_one = threading.Lock()


def first_pages(data: bytes, pages: int) -> bytes | None:
    """The file itself when it has at most ``pages`` pages, else a copy of
    the first ones. None when its pages can't be counted or cut: the caller
    then doesn't send it."""
    from core.child_env import loader_env
    from core.pdf_reader import shut_out_children

    if not _one.acquire(timeout=2 * SECONDS):
        return None
    shut_out_children()
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [sys.executable, "-I", __file__, str(int(pages))],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=SECONDS,
            check=False,
            env=loader_env(),  # none of the portal's settings or keys
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logging.getLogger(__name__).warning("pdf not cut", extra={"exc_type": type(exc).__name__})
        return None
    finally:
        _one.release()
    if done.returncode == SHORT_ENOUGH:
        return data
    return done.stdout if done.returncode == 0 and done.stdout else None


# A name a drawing really uses: followed by the operator that draws a picture or
# another drawing (Do), sets the font (Tf), a mask (gs) or a pattern (scn, SCN). One that
# only stands in the page keeps nothing, or a later page's picture would come along (#617).
_GAP = rb"(?:[\s\x00]|%[^\r\n]*[\r\n])*"
_USED = re.compile(
    rb"/([^\s\x00/()<>\[\]{}%]+)" + _GAP + rb"(?:[-+.\d]+" + _GAP + rb"Tf|Do|gs|scn|SCN)"
    rb"(?![^\s\x00/()<>\[\]{}%])"
)


def _names(content: bytes) -> set[str]:
    """The names a drawing uses ("#41" is how one spells the letter A), as pypdf writes
    the same name in a list."""
    from pypdf.generic import NameObject

    out = set()
    for name in _USED.findall(content):
        raw = re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), name)
        for charset in NameObject.CHARSETS:
            try:
                out.add(raw.decode(charset))
                break
            except UnicodeDecodeError:
                continue
    return out


def _read(entries, key: str):
    """The value itself, also when the file keeps it elsewhere (or None)."""
    return entries[key] if key in entries else None  # noqa: SIM401 - its get() does not follow


def _drawing(key: str, item) -> bytes | None:
    """What an entry of a list draws; None for a picture or a plain font."""
    from pypdf.generic import DictionaryObject, StreamObject

    if key == "/Font":  # one drawn letter by letter, or not
        letters = _read(item, "/CharProcs") if isinstance(item, DictionaryObject) else None
        if not isinstance(letters, DictionaryObject):
            return None
        return b"\n".join(
            letters[name].get_data() for name in letters if isinstance(letters[name], StreamObject)
        )
    if isinstance(item, StreamObject) and _read(item, "/Subtype") != "/Image":
        return item.get_data()
    return None


def _drawn(owner, content: bytes, resources, depth: int = 0) -> None:
    """Give ``owner`` (a page, or a drawing on it) a list of only the pictures
    and patterns its drawing names, also through drawings inside it that have
    no list of their own."""
    from pypdf.generic import DictionaryObject, NameObject

    if depth > 5:
        raise ValueError("drawings inside drawings")
    used = _names(content)
    lists = {k: resources[k].get_object() for k in SHARED if k in resources}
    kept: dict = {k: {} for k in lists}
    looked: set = set()
    more = True
    while more:  # a drawing can name others in the same list
        more = False
        for key, entries in lists.items():
            for name in entries:
                if name in kept[key] or name[1:] not in used:
                    continue
                kept[key][name] = entries.raw_get(name)
                more = True
                item = entries[name]
                if key == "/ExtGState":
                    mask = _read(item, "/SMask")
                    item = _read(mask, "/G") if isinstance(mask, DictionaryObject) else None
                drawn = _drawing(key, item)
                if drawn is None or id(item) in looked:
                    continue
                looked.add(id(item))
                own = _read(item, "/Resources")
                if own is not None:
                    _drawn(item, drawn, own, depth + 1)
                else:
                    used |= _names(drawn)
    small = DictionaryObject({k: resources.raw_get(k) for k in resources})
    for key in lists:
        small[NameObject(key)] = DictionaryObject(kept[key])
    owner[NameObject("/Resources")] = small


def _child(pages: int) -> int:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    import pypdf

    try:
        reader = pypdf.PdfReader(io.BytesIO(sys.stdin.buffer.read()))
        if reader.is_encrypted and not reader.decrypt(""):
            return 1
        if len(reader.pages) <= pages:
            return SHORT_ENOUGH
        writer = pypdf.PdfWriter()
        for page in reader.pages[:pages]:
            for key in [k for k in page if k not in KEEP and k != "/Parent"]:
                del page[key]
            contents = page.get_contents()
            if "/Resources" in page:
                drawing = contents.get_data() if contents is not None else b""
                _drawn(page, drawing, page["/Resources"].get_object())
            writer.add_page(page)
        out = io.BytesIO()
        writer.write(out)
    except Exception:  # whatever an odd file raises: not cut
        return 1
    sys.stdout.buffer.write(out.getvalue())
    return 0


if __name__ == "__main__":
    sys.exit(_child(int(sys.argv[1])))
