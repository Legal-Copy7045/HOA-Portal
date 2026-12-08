from django.apps import AppConfig


class GovernanceConfig(AppConfig):
    name = "governance"
    verbose_name = "Governance"

    def ready(self) -> None:
        # Registers the Annual Board Letter audit actions (D128).
        from governance import presidents_letter  # noqa: F401

        # The meeting notice is an owner communication (owner 2026-12-07).
        from governance.services import register_notice

        register_notice()
