from django.apps import AppConfig


class TasksConfig(AppConfig):
    name = "tasks"
    # tasks tables were created with integer ids (tasks.0001); settings.DEFAULT_AUTO_FIELD is BigAutoField.
    default_auto_field = "django.db.models.AutoField"
