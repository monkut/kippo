from django.core.checks import run_checks
from django.test import SimpleTestCase, override_settings

from commons.checks import check_host_url


class HostUrlCheckTestCase(SimpleTestCase):
    def test_unusable_host_url_is_reported(self):
        for host_url in ("", "http://127.0.0.1", "http://localhost:8000", "http://[::1]", "example.com"):
            with self.subTest(host_url=host_url), override_settings(DEBUG=False, HOST_URL=host_url):
                self.assertEqual([message.id for message in check_host_url(None)], ["commons.W001"])

    def test_public_host_url_is_accepted(self):
        with override_settings(DEBUG=False, HOST_URL="https://example.com"):
            self.assertEqual(check_host_url(None), [])

    def test_debug_is_not_checked(self):
        with override_settings(DEBUG=True, HOST_URL="http://127.0.0.1"):
            self.assertEqual(check_host_url(None), [])

    def test_check_is_registered(self):
        with override_settings(DEBUG=False, HOST_URL="http://127.0.0.1"):
            self.assertIn("commons.W001", [message.id for message in run_checks()])
