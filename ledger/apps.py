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
        from ledger import (
            chart_audit,  # noqa: F401  (the chart of accounts, 0.54.0)
            controls_audit,  # noqa: F401  (financial controls, 0.55.0)
            writeoff_audit,  # noqa: F401  (bad-debt write-offs, 0.55.0)
        )
        # Investments count in the one money source (D146, ledger/money.py).
        from ledger import investments, money

        money.register_investments(investments.totals)
        from ledger.allocation import on_entry_saved
        from ledger.models import LedgerEntry

        # Open-item accounting (D32-payments): number each new charge and apply
        # money for every new entry, whichever service posted it.
        post_save.connect(on_entry_saved, sender=LedgerEntry, dispatch_uid="ledger_allocation")
