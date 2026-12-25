from django.apps import AppConfig


class CommonsConfig(AppConfig):
    name = "commons"

    def ready(self) -> None:
        from . import checks  # noqa: F401, PLC0415
