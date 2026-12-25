"""JWTs that carry the user's permissions, so that an API request needs no user or membership lookup.

Only the access token carries them. They are read from the database each time an access token is made, also on
refresh, so a permission change applies when the current access token ends (`ACCESS_TOKEN_LIFETIME`).
Active when `settings.API_TOKEN_PERMISSIONS` is True. Tokens without the claim are authenticated with the lookup.
"""

import uuid
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DEFAULT_DB_ALIAS
from drf_spectacular.contrib import rest_framework_simplejwt as simplejwt_schema
from rest_framework_simplejwt import serializers, tokens

if TYPE_CHECKING:
    from .models import KippoUser

PERMISSIONS_CLAIM = "permissions"
USER_FIELDS = ("username", "is_superuser", "is_api_readonly")


class KippoRefreshToken(tokens.RefreshToken):
    @property
    def access_token(self) -> tokens.AccessToken:
        access = super().access_token
        if settings.API_TOKEN_PERMISSIONS:
            user = get_user_model().objects.only(*USER_FIELDS).get(pk=self["user_id"])
            organization_ids = user.organizationmembership_set.values_list("organization", flat=True)
            access[PERMISSIONS_CLAIM] = {
                **{field: getattr(user, field) for field in USER_FIELDS},
                "organizations": [str(organization_id) for organization_id in organization_ids],
            }
        return access


def get_user_from_claims(token: tokens.Token) -> "KippoUser | None":
    """The token's user without a query, or None when the lookup is needed. Fields that are not in the token load on first use."""
    if not settings.API_TOKEN_PERMISSIONS or PERMISSIONS_CLAIM not in token:
        return None
    permissions = token[PERMISSIONS_CLAIM]
    values = {"id": uuid.UUID(token["user_id"]), **{field: permissions[field] for field in USER_FIELDS}}
    user_model = get_user_model()
    # from_db takes the values in the order of the model's fields
    field_names = [field.attname for field in user_model._meta.concrete_fields if field.attname in values]
    user = user_model.from_db(DEFAULT_DB_ALIAS, field_names, [values[name] for name in field_names])
    # read by the organization scoping in commons.viewsets
    user._organization_ids_cache = {uuid.UUID(organization_id) for organization_id in permissions["organizations"]}
    return user


# The names match the simplejwt serializers because the OpenAPI component names come from them
class TokenObtainPairSerializer(serializers.TokenObtainPairSerializer):
    token_class = KippoRefreshToken


class TokenRefreshSerializer(serializers.TokenRefreshSerializer):
    token_class = KippoRefreshToken


class TokenObtainPairSchema(simplejwt_schema.TokenObtainPairSerializerExtension):
    target_class = "accounts.tokens.TokenObtainPairSerializer"


class TokenRefreshSchema(simplejwt_schema.TokenRefreshSerializerExtension):
    target_class = "accounts.tokens.TokenRefreshSerializer"
