"""The ``blank`` demo dataset: an empty portal (owner's request, 0.45.0, D98).

    python manage.py seed_demo --dataset blank

No homes, no owners, no board, no documents and no history: only the real
logins a reseed keeps (``keep_logins``: the sysadmins and other non-demo
logins, with their passkeys and authenticator apps). Community settings stay
at their defaults, so the portal opens on the Community setup wizard and the
register import, as a new community's would. Fresh start is the dataset with
44 homes, their owners and a declarant board. It starts in initial setup mode
(D112), as a fresh install does.
"""

from __future__ import annotations

from community.demo import SeedResult


def seed() -> SeedResult:
    # Nothing to create: the reseed emptied the database and put the real
    # logins back before this runs. Like a fresh install, it starts in
    # initial setup mode (D112) until the setup wizard is complete.
    from community import demo
    from core import setup_mode

    if not demo.config_kept():  # a reseed keeps the setup mode state (D-RESEED)
        setup_mode.start(reason="blank dataset")
    demo.default_chart()  # a chart of accounts unless one was kept (D-RESEED)
    return SeedResult(
        summary=(
            "Blank portal: no homes, owners, board or history; settings at their defaults. "
            "Sign in with your own login and start with the setup wizard and the register "
            "import."
        )
    )
