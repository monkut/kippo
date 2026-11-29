from io import StringIO

from django.core.management import call_command
from django.test import TestCase


class MigrationDriftTestCase(TestCase):
    def test_models_match_migrations(self):
        """A model change committed without its migration is picked up by the next unrelated makemigrations."""
        output = StringIO()
        try:
            call_command("makemigrations", "--check", "--dry-run", interactive=False, stdout=output, stderr=StringIO())
        except SystemExit:
            self.fail(f"models differ from migrations, run makemigrations:\n{output.getvalue()}")
