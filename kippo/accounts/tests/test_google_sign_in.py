from unittest import mock

from commons.tests import DEFAULT_FIXTURES
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory, TestCase, override_settings
from social_django.models import UserSocialAuth
from social_django.utils import load_backend, load_strategy

from accounts.exceptions import DeactivatedUserError
from accounts.models import KippoOrganization, KippoUser, OrganizationInvite, OrganizationMembership

EMAIL = "taro@example.com"
GOOGLE_SUB = "109876543210"
PROFILE = {"sub": GOOGLE_SUB, "id": GOOGLE_SUB, "email": EMAIL, "email_verified": True, "name": "Taro", "given_name": "Taro", "family_name": "Y"}


@override_settings(SOCIAL_AUTH_GOOGLE_OAUTH2_KEY="key", SOCIAL_AUTH_GOOGLE_OAUTH2_SECRET="secret")  # noqa: S106
class GoogleSignInTestCase(TestCase):
    """The sign-in pipeline with Google's answer to the profile request; no network."""

    fixtures = DEFAULT_FIXTURES

    def _sign_in(self) -> KippoUser:
        request = RequestFactory().get("/complete/google-oauth2/")
        SessionMiddleware(lambda _: None).process_request(request)
        backend = load_backend(load_strategy(request), "google-oauth2", redirect_uri="/complete/google-oauth2/")
        token_info = {"aud": "key", "azp": "key", "sub": GOOGLE_SUB, "expires_in": "3599"}
        with (
            mock.patch.object(type(backend), "get_json", return_value=token_info),
            mock.patch.object(type(backend), "user_data", return_value=dict(PROFILE)),
        ):
            return backend.do_auth("access-token", response={"access_token": "access-token", "token_type": "Bearer"})

    def test_existing_account_is_found_and_not_duplicated(self):
        """Accounts linked before the library stored the kind of identifier have the email as uid."""
        user = KippoUser.objects.create_user(username="taro", email=EMAIL)
        UserSocialAuth.objects.create(user=user, provider="google-oauth2", uid=EMAIL, id_key="email")
        users_before = KippoUser.objects.count()

        self.assertEqual(self._sign_in(), user)
        self.assertEqual(KippoUser.objects.count(), users_before)
        self.assertEqual(self._sign_in(), user)  # and at the next sign-in
        self.assertEqual(UserSocialAuth.objects.filter(user=user).count(), 1)

    def test_first_sign_in_creates_one_account(self):
        first = self._sign_in()
        self.assertEqual(first.email, EMAIL)
        self.assertEqual(self._sign_in(), first)

    def test_deactivated_user_is_refused_and_stays_deactivated(self):
        user = self._sign_in()
        manager = KippoUser.objects.get(username="github-manager")
        organization = KippoOrganization.objects.create(name="org", github_organization_name="org", created_by=manager, updated_by=manager)
        invite = OrganizationInvite.objects.create(organization=organization, email=EMAIL, created_by=manager, updated_by=manager)
        KippoUser.objects.filter(pk=user.pk).update(is_active=False)

        with self.assertRaisesMessage(DeactivatedUserError, "This account is deactivated."):
            self._sign_in()
        user.refresh_from_db()
        invite.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertFalse(invite.is_complete)
        self.assertFalse(OrganizationMembership.objects.filter(user=user).exists())
