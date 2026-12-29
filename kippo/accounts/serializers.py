"""Serializers for Accounts API."""

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from .domain_verification import get_record_name
from .models import Country, EmailDomain, KippoOrganization, OrganizationHoliday, PersonalHoliday, PublicHoliday


class OrganizationSerializer(serializers.Serializer):
    """Minimal projection of a `KippoOrganization` for the org-listing endpoint.

    Used by `GET /api/organizations/` so kippo-ui can render an org picker
    without needing to embed the full admin model. Per kippo#14.
    """

    id = serializers.UUIDField(help_text="KippoOrganization primary key.")
    name = serializers.CharField()
    github_organization_name = serializers.CharField()
    # Optional in the schema (always present in the response) so clients generated from an older schema keep compiling.
    is_admin = serializers.BooleanField(required=False, help_text="The requesting user administers the organization (kippo#138).")
    listener_api_url = serializers.CharField(
        allow_blank=True,
        help_text="kiconia-kippo-listener API base URL; empty when the organization has no listener (kippo#66).",
    )
    listener_api_key = serializers.CharField(
        allow_blank=True,
        help_text="kiconia-kippo-listener X-API-Key; empty when unset (kippo#66).",
    )

    def to_representation(self, instance: KippoOrganization) -> dict:
        user = self.context["request"].user
        if not hasattr(self, "_admin_organization_ids"):  # one query for the whole list
            self._admin_organization_ids = set(user.admin_organizations.values_list("pk", flat=True))
        return {**super().to_representation(instance), "is_admin": user.is_superuser or instance.pk in self._admin_organization_ids}


class OrganizationSettingsSerializer(serializers.ModelSerializer):
    """The settings an organization admin manages (kippo#138). Tokens and secrets are left out on purpose."""

    default_holiday_country = serializers.SlugRelatedField(
        slug_field="alpha_3",
        queryset=Country.objects.all(),
        allow_null=True,
        required=False,
        help_text=_("ISO-3166 3 letter abbreviation, e.g. JPN. Its public holidays apply to members without a holiday country"),
    )

    class Meta:
        model = KippoOrganization
        fields = [
            "id",
            "name",
            "day_workhours",
            "fiscalyear_start_month",
            "timezone_name",
            "default_holiday_country",
            "weekly_effort_close_offset_days",
            "weekly_project_time_deadline",
            "project_assignment_member_soft_ceiling",
            "google_forms_project_survey_url",
            "google_forms_project_survey_projectid_entryid",
        ]
        read_only_fields = ["id"]
        extra_kwargs = {"day_workhours": {"min_value": 1, "max_value": 24}}

    def validate_google_forms_project_survey_url(self, value: str) -> str:
        # the rule of KippoOrganization.clean()
        if value and not value.endswith("viewform"):
            raise serializers.ValidationError(_('The Google Forms URL has to end with "viewform".'))
        return value


class OrganizationEmailDomainSerializer(serializers.ModelSerializer):
    """An email domain whose users join the organization at their first Google sign-in, once it is verified (kippo#138)."""

    is_verified = serializers.SerializerMethodField(help_text="False: the domain has no effect yet.")
    verification_record_name = serializers.SerializerMethodField(help_text="Name of the DNS TXT record to create.")

    class Meta:
        model = EmailDomain
        fields = ["id", "organization", "domain", "is_verified", "verified_datetime", "verification_record_name", "verification_token"]
        read_only_fields = ["id", "verified_datetime", "verification_token"]

    def get_is_verified(self, obj: EmailDomain) -> bool:
        return obj.verified_datetime is not None

    def get_verification_record_name(self, obj: EmailDomain) -> str:
        return get_record_name(obj.domain)

    def validate_organization(self, value: KippoOrganization) -> KippoOrganization:
        if not self.context["request"].user.is_organization_admin_of(value):
            raise serializers.ValidationError(_("Only superusers and admins of the organization may manage its email domains."))
        return value

    def validate_domain(self, value: str) -> str:
        value = value.strip().lower()
        try:
            EmailDomain(domain=value).clean()
        except DjangoValidationError as e:
            raise serializers.ValidationError(e.messages) from e
        return value

    def validate(self, attrs: dict) -> dict:
        if EmailDomain.objects.filter(organization=attrs["organization"], domain__iexact=attrs["domain"]).exists():
            raise serializers.ValidationError({"domain": _("The organization already has this domain.")})
        return attrs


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
