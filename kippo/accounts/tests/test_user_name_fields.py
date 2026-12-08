import importlib

from commons.functions import to_fullwidth_katakana
from commons.tests import IsStaffModelAdminTestCaseBase
from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from rest_framework.test import APIClient

from accounts.models import KippoUser, OrganizationMembership

backfill_migration = importlib.import_module("accounts.migrations.0025_backfill_kippouser_name_latin")

NAME_FIELDS = ("first_name", "last_name", "first_name_kana", "last_name_kana", "first_name_latin", "last_name_latin")


class ToFullwidthKatakanaTestCase(SimpleTestCase):
    def test_conversions(self):
        cases = {
            "たなか": "タナカ",  # hiragana
            "ｶｽﾞﾖｼ": "カズヨシ",  # half-width, voiced mark combined
            "シェーン": "シェーン",  # already full-width
            " ゝゞ ": "ヽヾ",  # iteration marks, surrounding space stripped
            "": "",
            "Tanaka": "Tanaka",  # non-kana kept (rejected later by validate_katakana)
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(to_fullwidth_katakana(value), expected)


class KippoUserNameKanaTestCase(IsStaffModelAdminTestCaseBase):
    def test_save_normalizes_kana(self):
        user = KippoUser.objects.create(username="kana-user", last_name_kana="たなか", first_name_kana="ｶｽﾞﾖｼ")
        user.refresh_from_db()
        self.assertEqual((user.last_name_kana, user.first_name_kana), ("タナカ", "カズヨシ"))

    def test_clean_fields_accepts_normalizable_kana(self):
        user = KippoUser(username="kana-user", last_name_kana="たなか", first_name_kana="カズヨシ")
        user.clean_fields(exclude=["password"])
        self.assertEqual(user.last_name_kana, "タナカ")

    def test_clean_fields_rejects_non_kana(self):
        for value in ("Tanaka", "田中", "タナカ 1"):
            with self.subTest(value=value):
                user = KippoUser(username="kana-user", last_name_kana=value)
                with self.assertRaises(ValidationError) as context:
                    user.clean_fields(exclude=["password"])
                self.assertIn("last_name_kana", context.exception.message_dict)

    def test_blank_kana_is_valid(self):
        KippoUser(username="kana-user").clean_fields(exclude=["password"])


class KippoUserNameApiTestCase(IsStaffModelAdminTestCaseBase):
    def setUp(self):
        super().setUp()
        self.user = self.staffuser_with_org
        self.user.last_name, self.user.first_name = "田中", "和義"
        self.user.last_name_kana, self.user.first_name_kana = "タナカ", "カズヨシ"
        self.user.last_name_latin, self.user.first_name_latin = "Tanaka", "Kazuyoshi"
        self.user.save()
        self.expected = {
            "first_name": "和義",
            "last_name": "田中",
            "first_name_kana": "カズヨシ",
            "last_name_kana": "タナカ",
            "first_name_latin": "Kazuyoshi",
            "last_name_latin": "Tanaka",
        }
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_me_returns_all_name_fields(self):
        data = self.client.get(f"{settings.URL_PREFIX}/api/auth/me/").json()
        self.assertEqual({field: data[field] for field in NAME_FIELDS}, self.expected)

    def test_members_return_all_name_fields_blank_when_unset(self):
        unset = KippoUser.objects.create(username="no-names")
        OrganizationMembership.objects.create(
            user=unset, organization=self.organization, created_by=self.github_manager, updated_by=self.github_manager
        )
        response = self.client.get(f"{settings.URL_PREFIX}/api/organizations/{self.organization.id}/members/")
        self.assertEqual(response.status_code, 200, response.content)
        members = {member["username"]: member for member in response.json()["members"]}
        self.assertEqual({field: members[self.user.username][field] for field in NAME_FIELDS}, self.expected)
        self.assertEqual({field: members["no-names"][field] for field in NAME_FIELDS}, dict.fromkeys(NAME_FIELDS, ""))

    def test_new_member_name_fields_are_optional_in_the_schema(self):
        """Clients generated from an older schema build typed member objects; a new required field would break them."""
        response = self.client.get(f"{settings.URL_PREFIX}/api/schema/", {"format": "json"})
        member = response.json()["components"]["schemas"]["OrganizationMemberDetail"]
        for field in ("first_name_kana", "last_name_kana", "first_name_latin", "last_name_latin"):
            with self.subTest(field=field):
                self.assertIn(field, member["properties"])
                self.assertNotIn(field, member.get("required", []))


class BackfillNameLatinMigrationTestCase(IsStaffModelAdminTestCaseBase):
    def _create(self, username: str, **fields) -> KippoUser:
        return KippoUser.objects.create(username=username, **fields)

    def test_backfill(self):
        cases = {
            # username: (create fields, expected (first_name_latin, last_name_latin))
            "lowercase": ({"first_name": "goro", "last_name": "kaiho"}, ("Goro", "Kaiho")),
            "uppercase": ({"first_name": "SHANE", "last_name": "O'BRIEN"}, ("Shane", "O'Brien")),
            "mixed-case-kept": ({"first_name": "Zoë", "last_name": "McDonald"}, ("Zoë", "McDonald")),
            "kanji-skipped": ({"first_name": "水紀", "last_name": "田村"}, ("", "")),
            "half-kanji": ({"first_name": "taihei", "last_name": "大木"}, ("Taihei", "")),
            "existing-latin-kept": ({"first_name": "goro", "first_name_latin": "Gorou"}, ("Gorou", "")),
            "blank": ({}, ("", "")),
        }
        for username, (fields, _expected) in cases.items():
            self._create(username, **fields)

        backfill_migration.backfill_name_latin(apps, None)

        for username, (fields, expected) in cases.items():
            with self.subTest(username=username):
                user = KippoUser.objects.get(username=username)
                self.assertEqual((user.first_name_latin, user.last_name_latin), expected)
                # source names are never rewritten
                self.assertEqual(user.first_name, fields.get("first_name", ""))
                self.assertEqual(user.last_name, fields.get("last_name", ""))
