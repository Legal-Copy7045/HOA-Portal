from django.apps import AppConfig


class AnalyticsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "analytics"
    verbose_name = "Site use"

    def ready(self):
        from analytics import recorder

        recorder.watch_forms()
