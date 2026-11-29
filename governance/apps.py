from django.apps import AppConfig


class GovernanceConfig(AppConfig):
    name = "governance"
    verbose_name = "Governance"

    def ready(self) -> None:
        # Registers the President's letter audit actions (D128).
        from governance import presidents_letter  # noqa: F401
