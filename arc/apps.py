from django.apps import AppConfig


class ArcConfig(AppConfig):
    name = "arc"
    verbose_name = "Architectural review"

    def ready(self):
        # 0.88.0 review (B3): files removed from a draft do not count toward
        # the request's attachment caps.
        from arc.services import removed_file_ids
        from documents.attachments import register_not_counted

        register_not_counted("arc.arcrequest", removed_file_ids)
