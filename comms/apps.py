from django.apps import AppConfig


class CommsConfig(AppConfig):
    name = "comms"
    verbose_name = "Communications"

    def ready(self):
        from comms import exports  # noqa: F401  (registers the data-export section)
        from comms.services import register_announcements

        # An announcement also mailed is an owner notice (owner 2026-12-07).
        register_announcements()
