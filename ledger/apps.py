from django.apps import AppConfig


class LedgerConfig(AppConfig):
    name = "ledger"
    verbose_name = "Owner ledger and finance"

    def ready(self) -> None:
        from django.db.models.signals import post_save

        from ledger import exports  # noqa: F401  (registers the data-export section)
        from ledger.books.audit_actions import register_all

        register_all()  # books and close (D69-D71)
        from ledger.historic.audit_actions import register_all as historic_actions

        historic_actions()  # historic data and finance insights (D129, D130)
        # Investments count in the one money source (D147, ledger/money.py).
        from ledger import (
            chart_audit,  # noqa: F401  (the chart of accounts, 0.54.0)
            controls_audit,  # noqa: F401  (financial controls, 0.55.0)
            investments,
            money,
            writeoff_audit,  # noqa: F401  (bad-debt write-offs, 0.55.0)
        )

        money.register_investments(investments.totals)
        # The special assessment notice is an owner communication (owner
        # 2026-12-07, comms.owner_comms).
        from ledger.special_assessments import register_notice

        register_notice()
        from ledger.services import register_budget_notices

        register_budget_notices()
        from ledger.allocation import on_entry_saved
        from ledger.models import LedgerEntry

        # Open-item accounting (D32-payments): number each new charge and apply
        # money for every new entry, whichever service posted it.
        post_save.connect(on_entry_saved, sender=LedgerEntry, dispatch_uid="ledger_allocation")
