"""The outside security review pack (docs/security-review/) stays true to the code.

Every repository path it quotes in backticks exists, every claim ID it cites is
in regression/claims.yaml, and it names no host outside the reserved example
domains. No database needed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "docs" / "security-review"
FILES = sorted(PACK.glob("*.md"))
TOP_DIRS = {p.name for p in ROOT.iterdir() if p.is_dir() and not p.name.startswith(".")} | {
    ".github",
    ".gitleaks.toml",
}

# `some/path.ext` or `some/dir/` inside backticks, starting at a top-level directory.
PATH_RE = re.compile(r"`(\.?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.*<>-]+)*/?)`")
CLAIM_RE = re.compile(r"CLM-\d{3}")
HOST_RE = re.compile(r"\b(?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|app)\b", re.I)
ALLOWED_HOSTS = (
    "example.org",
    "example.com",
    "claude.ai",
    "github.com",
)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_the_pack_has_its_six_parts_and_an_index():
    names = {p.name for p in FILES}
    assert "README.md" in names
    for prefix in ("01-", "02-", "03-", "04-", "05-", "06-"):
        assert any(n.startswith(prefix) for n in names), prefix
    index = _text(PACK / "README.md")
    for p in FILES:
        if p.name != "README.md":
            assert p.name in index, f"README.md does not link {p.name}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_quoted_repository_path_exists(path):
    missing = []
    for ref in PATH_RE.findall(_text(path)):
        first = ref.split("/", 1)[0]
        if first not in TOP_DIRS or "<" in ref or "*" in ref:
            continue
        if ref.startswith("regression/out/"):
            continue  # a run's output (ignored by git), made by the command beside it
        if "/" not in ref and "." not in ref:
            continue  # a bare word that happens to name a directory
        if not (ROOT / ref.rstrip("/")).exists():
            missing.append(ref)
    assert not missing, f"{path.name} quotes paths that do not exist: {missing}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_cited_claim_exists(path):
    known = set(CLAIM_RE.findall(_text(ROOT / "regression" / "claims.yaml")))
    unknown = sorted(set(CLAIM_RE.findall(_text(path))) - known)
    assert not unknown, f"{path.name} cites claims not in regression/claims.yaml: {unknown}"


def test_the_threat_model_maps_every_boundary_to_claims():
    text = _text(PACK / "03-threat-model.md")
    for n in range(1, 9):
        section = text.split(f"## TB{n}:", 1)
        assert len(section) == 2, f"TB{n} missing"
        body = section[1].split("\n## ", 1)[0]
        assert CLAIM_RE.search(body), f"TB{n} cites no claim"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_real_host_names(path):
    bad = []
    for host in HOST_RE.findall(_text(path)):
        h = host.lower()
        if h.endswith(ALLOWED_HOSTS):
            continue
        bad.append(host)
    assert not bad, f"{path.name} names hosts outside the example domains: {bad}"


def test_security_rules_link_the_pack():
    assert "docs/security-review/README.md" in _text(ROOT / "docs" / "claude" / "security.md")
