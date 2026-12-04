"""Owner 2026-12-04: the own-home refusal on "Make it a new item" says
plainly why and who does it (it read "This is your own household's: another
board member makes it.")."""

from pathlib import Path

OLD = "your own household's: another board member makes it"
NEW = (
    "This email is about your own home, so you can't make it into an item. ",
    "Another board member will need to do it.",
)


def test_own_home_refusal_is_plain():
    for path in ("arc/services.py", "governance/services.py", "operations/services.py"):
        text = Path(path).read_text()
        assert OLD not in text, path
        assert all(part in text for part in NEW), path
