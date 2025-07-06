from django.apps import AppConfig


class IndexerConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "indexer"

    def ready(self):
        # Importing so django-background-task can find the tasks
        import indexer.tasks.indexing  # noqa: F401
