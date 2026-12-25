import os
from unittest import mock

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from kippo.settings import DEVELOPMENT_SECRET_KEY, get_secret_key

ON_LAMBDA = {"AWS_LAMBDA_FUNCTION_NAME": "kippo-prod"}


class SecretKeyTestCase(SimpleTestCase):
    def test_environment_variable_is_used(self):
        for environment in ({}, ON_LAMBDA):
            with self.subTest(environment=environment), mock.patch.dict(os.environ, {**environment, "SECRET_KEY": "from-environment"}, clear=True):
                self.assertEqual(get_secret_key(), "from-environment")

    def test_missing_or_empty_key_is_refused_on_lambda(self):
        for environment in (ON_LAMBDA, {**ON_LAMBDA, "SECRET_KEY": ""}):
            with (
                self.subTest(environment=environment),
                mock.patch.dict(os.environ, environment, clear=True),
                self.assertRaisesMessage(ImproperlyConfigured, "SECRET_KEY"),
            ):
                get_secret_key()

    def test_development_key_outside_lambda(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(get_secret_key(), DEVELOPMENT_SECRET_KEY)
