from django.apps import AppConfig
from django.conf import settings
from django.utils.module_loading import import_string


class BlogConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "blog"

    def ready(self):
        import blog.signals
        from filebrowser.sites import site

        # FileBrowseField and the URL patterns both hold this singleton.
        config = getattr(settings, "FILEBROWSER_STORAGE", None)
        if config is not None:
            site.storage = import_string(config["BACKEND"])(**config.get("OPTIONS", {}))
