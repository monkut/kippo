"""Serializers for Accounts API."""

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from .invitations import get_sign_in_url
from .models import Country, KippoOrganization, OrganizationHoliday, OrganizationInvite, OrganizationMembership, PersonalHoliday, PublicHoliday


class OrganizationSerializer(serializers.Serializer):
    """Minimal projection of a `KippoOrganization` for the org-listing endpoint.

    Used by `GET /api/organizations/` so kippo-ui can render an org picker
    without needing to embed the full admin model. Per kippo#14.
    """

    id = serializers.UUIDField(help_text="KippoOrganization primary key.")
    name = serializers.CharField()
    github_organization_name = serializers.CharField()
    listener_api_url = serializers.CharField(
        allow_blank=True,
        help_text="kiconia-kippo-listener API base URL; empty when the organization has no listener (kippo#66).",
    )
    listener_api_key = serializers.CharField(
        allow_blank=True,
        help_text="kiconia-kippo-listener X-API-Key; empty when unset (kippo#66).",
    )


class OrganizationMemberDetailSerializer(serializers.Serializer):
    """Org-scoped projection of `KippoUser` joined with their `OrganizationMembership`.

    Returned by `GET /api/organizations/<id>/members/`. Adds the per-org PII
    (`email`, `slack_*`) that `projects.serializers.OrganizationMemberSerializer`
    intentionally omits — keep these two serializers separate so the per-project
    contract consumed by kippo-ui#57 is not coupled to this richer shape. Per kippo#14.
    """

    user_id = serializers.UUIDField(help_text="KippoUser primary key.")
    username = serializers.CharField()
    display_name = serializers.CharField(help_text="Composed first + last + (github_login).")
    first_name = serializers.CharField(allow_blank=True, help_text="Given name in the person's own script (kanji/kana or Latin).")
    last_name = serializers.CharField(allow_blank=True, help_text="Surname in the person's own script (kanji/kana or Latin).")
    # Optional in the schema (always present in the response) so clients generated from an older schema keep compiling.
    first_name_kana = serializers.CharField(required=False, allow_blank=True, help_text="Given name reading, full-width katakana (kippo#101).")
    last_name_kana = serializers.CharField(required=False, allow_blank=True, help_text="Surname reading, full-width katakana (kippo#101).")
    first_name_latin = serializers.CharField(required=False, allow_blank=True, help_text="Given name in Latin script (kippo#101).")
    last_name_latin = serializers.CharField(required=False, allow_blank=True, help_text="Surname in Latin script (kippo#101).")
    email = serializers.CharField(allow_blank=True, help_text="Per-org email from OrganizationMembership, not KippoUser.")
    github_login = serializers.CharField(allow_blank=True)
    is_developer = serializers.BooleanField()
    is_project_manager = serializers.BooleanField()
    is_intern = serializers.BooleanField()
    # Optional in the schema (always present in the response) so clients generated from an older schema keep compiling.
    is_assignable = serializers.BooleanField(
        required=False,
        help_text="OrganizationMembership.is_assignable: listed in the project-assignment UIs (kippo#102).",
    )
    # Optional in the schema (always present in the response) so clients generated from an older schema keep compiling.
    is_staff = serializers.BooleanField(
        required=False,
        help_text="KippoUser.is_staff: set from the member's email domain (EmailDomain.is_staff_domain).",
    )
    slack_username = serializers.CharField(allow_blank=True)
    slack_user_id = serializers.CharField(allow_blank=True)
    slack_image_url = serializers.CharField(allow_blank=True)
    # Optional in the schema (always present in the response) so clients generated from an older
    # schema keep compiling.
    timezone_name = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text="KippoUser.timezone_name: the IANA timezone set on the user. Blank when not set (kippo#80).",
    )
    effective_timezone_name = serializers.CharField(
        required=False,
        help_text=(
            "IANA timezone the member works in: timezone_name, else the holiday country's timezone "
            "(when the whole country keeps one time), else this organization's, else Asia/Tokyo (kippo#80)."
        ),
    )
    available_work_days = serializers.IntegerField(
        required=False,
        allow_null=True,
        help_text=(
            "Workdays this member is available in the calendar month requested via "
            "the `month` query parameter (committed weekdays minus public/personal "
            "holidays). Null/absent when `month` is not provided."
        ),
    )


class PersonalHolidaySerializer(serializers.ModelSerializer):
    """Serializer for PersonalHoliday model.

    The `user` field is auto-set to the current authenticated user on create.
    Users can only create personal holidays for themselves.
    """

    user_username = serializers.CharField(source="user.username", read_only=True)
    user_display_name = serializers.SerializerMethodField()

    class Meta:
        model = PersonalHoliday
        fields = [
            "id",
            "user",
            "user_username",
            "user_display_name",
            "day",
            "is_half",
            "duration",
            "created_datetime",
            "updated_datetime",
        ]
        read_only_fields = [
            "id",
            "user",
            "user_username",
            "user_display_name",
            "created_datetime",
            "updated_datetime",
        ]

    def get_user_display_name(self, obj: PersonalHoliday) -> str:
        """Get the user's display name."""
        user = obj.user
        if hasattr(user, "display_name"):
            return user.display_name
        return f"{user.first_name} {user.last_name}".strip() or user.username


class PublicHolidaySerializer(serializers.ModelSerializer):
    """Serializer for PublicHoliday model.

    Read: the public holidays of a country. Write (create): `country` is the ISO-3166 alpha-3 code.
    """

    country = serializers.CharField(write_only=True, max_length=3, help_text=_("ISO-3166 3 letter abbreviation, e.g. JPN"))
    country_name = serializers.CharField(source="country.name", read_only=True)

    class Meta:
        model = PublicHoliday
        fields = [
            "id",
            "name",
            "day",
            "country",
            "country_name",
        ]
        read_only_fields = ["id", "country_name"]

    def validate_country(self, value: str) -> Country:
        country = Country.objects.filter(alpha_3=value.upper()).first()
        if country is None:
            raise serializers.ValidationError(_("Unknown country code."))
        return country

    def validate(self, attrs: dict) -> dict:
        if PublicHoliday.objects.filter(country=attrs["country"], day=attrs["day"]).exists():
            raise serializers.ValidationError({"day": _("A public holiday is already registered for this country and day.")})
        return attrs


class OrganizationHolidaySerializer(serializers.ModelSerializer):
    """Serializer for OrganizationHoliday model (会社休日, kippo#107)."""

    organization_name = serializers.CharField(source="organization.name", read_only=True)

    class Meta:
        model = OrganizationHoliday
        fields = [
            "id",
            "organization",
            "organization_name",
            "name",
            "day",
        ]
        read_only_fields = ["id", "organization_name"]

    def validate_organization(self, value: KippoOrganization) -> KippoOrganization:
        if not self.context["request"].user.is_organization_admin_of(value):
            raise serializers.ValidationError(_("Only superusers and admins of the organization may add its holidays."))
        return value


class OrganizationInviteSerializer(serializers.ModelSerializer):
    """An invitation to an organization (kippo#140)."""

    organization_name = serializers.CharField(source="organization.name", read_only=True)
    is_expired = serializers.SerializerMethodField()

    class Meta:
        model = OrganizationInvite
        fields = [
            "id",
            "organization",
            "organization_name",
            "email",
            "expiration_date",
            "is_expired",
            "is_complete",
            "processed_datetime",
            "created_datetime",
        ]
        read_only_fields = ["id", "expiration_date", "is_complete", "processed_datetime", "created_datetime"]

    def get_is_expired(self, obj: OrganizationInvite) -> bool:
        return not obj.is_complete and obj.expiration_date < timezone.localdate()

    def validate_organization(self, value: KippoOrganization) -> KippoOrganization:
        if not self.context["request"].user.is_organization_admin_of(value):
            raise serializers.ValidationError(_("Only superusers and admins of the organization may invite people."))
        return value

    def validate_email(self, value: str) -> str:
        return value.lower()

    def validate(self, attrs: dict) -> dict:
        organization, email = attrs["organization"], attrs["email"]
        members = OrganizationMembership.objects.filter(organization=organization)
        if members.filter(Q(email__iexact=email) | Q(user__email__iexact=email)).exists():
            raise serializers.ValidationError({"email": _("このメールアドレスのユーザーは、すでに組織のメンバーです。")})
        if OrganizationInvite.objects.filter(organization=organization, email__iexact=email, is_complete=False).exists():
            raise serializers.ValidationError({"email": _("このメールアドレスは、すでに招待されています。招待を再送してください。")})
        return attrs


class OrganizationInviteSentSerializer(OrganizationInviteSerializer):
    """An invitation that was just created or sent again."""

    email_sent = serializers.BooleanField(read_only=True, help_text="False: no email was sent; pass `sign_in_url` on to the invited person.")
    sign_in_url = serializers.CharField(read_only=True)

    class Meta(OrganizationInviteSerializer.Meta):
        fields = [*OrganizationInviteSerializer.Meta.fields, "email_sent", "sign_in_url"]

    def to_representation(self, instance: OrganizationInvite) -> dict:
        instance.sign_in_url = get_sign_in_url()
        return super().to_representation(instance)
