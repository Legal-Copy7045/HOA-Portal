"""The public Verify page in a real browser (D-VERIFY-REDESIGN): a chosen PDF is
checked at once and keeps the code. Fictional data only."""

from __future__ import annotations

import os
import subprocess  # nosec B404 - runs node on the repository's own test script
from pathlib import Path

import pytest

from community.tests.factories import make_member
from documents import services as documents
from documents.tests.test_esign import real_pdf, send, sign_via_page, signed_bytes
from governance.tests.test_live_poll_js import (  # noqa: F401
    LIMIT,
    NODE,
    ROOT,
    _allow_flush,
    _node_has_playwright,
    server,
)

SCRIPT = Path(__file__).resolve().parent / "js" / "verify_browser.js"


@pytest.mark.skipif(not _node_has_playwright(), reason="Playwright is not installed for node")
@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_code_then_a_copy_checked_in_a_real_browser(
    client,
    settings,
    server,  # noqa: F811
    tmp_path,
):
    settings.STATIC_ROOT = str(ROOT / "static")  # served from here, never collected
    board, signer = make_member(board=True), make_member(board=True)
    document = documents.create_document(
        title="Code of conduct",
        category="policies",
        visibility="board",
        file=real_pdf(pages=2),
        actor=board,
    )
    envelope = send(board, document, [signer])
    sign_via_page(client, signer, envelope)
    good, bad = tmp_path / "good.pdf", tmp_path / "bad.pdf"
    good.write_bytes(signed_bytes(envelope))
    bad.write_bytes(signed_bytes(envelope) + b"\n%changed")
    run = subprocess.run(  # noqa: S603  # nosec B603
        [NODE, str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=LIMIT,
        check=False,
        cwd=ROOT,
        env={
            **os.environ,
            "VERIFY_BASE": server,
            "VERIFY_CODE": envelope.ref,
            "VERIFY_GOOD": str(good),
            "VERIFY_BAD": str(bad),
        },
    )
    assert run.returncode == 0 and "OK" in run.stdout, run.stdout + run.stderr
