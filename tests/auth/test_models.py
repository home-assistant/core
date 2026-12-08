"""Tests for the auth models."""

from datetime import timedelta
import logging

import pytest

from homeassistant.auth import models, permissions


def test_owner_fetching_owner_permissions() -> None:
    """Test we fetch the owner permissions for an owner user."""
    group = models.Group(name="Test Group", policy={})
    owner = models.User(
        name="Test User", perm_lookup=None, groups=[group], is_owner=True
    )
    assert owner.permissions is permissions.OwnerPermissions


def test_permissions_merged() -> None:
    """Test we merge the groups permissions."""
    group = models.Group(
        name="Test Group", policy={"entities": {"domains": {"switch": True}}}
    )
    group2 = models.Group(
        name="Test Group", policy={"entities": {"entity_ids": {"light.kitchen": True}}}
    )
    user = models.User(name="Test User", perm_lookup=None, groups=[group, group2])
    # Make sure we cache instance
    assert user.permissions is user.permissions

    assert user.permissions.check_entity("switch.bla", "read") is True
    assert user.permissions.check_entity("light.kitchen", "read") is True
    assert user.permissions.check_entity("light.not_kitchen", "read") is False


def test_cache_cleared_on_group_change() -> None:
    """Test we clear the cache when a group changes."""
    group = models.Group(
        name="Test Group", policy={"entities": {"domains": {"switch": True}}}
    )
    admin_group = models.Group(
        name="Admin group", id=models.GROUP_ID_ADMIN, policy={"entities": {}}
    )
    user = models.User(
        name="Test User", perm_lookup=None, groups=[group], is_active=True
    )
    # Make sure we cache instance
    assert user.permissions is user.permissions

    # Make sure we cache is_admin
    assert user.is_admin is user.is_admin
    assert user.is_active is True

    user.groups = []
    assert user.groups == []
    assert user.is_admin is False

    user.is_owner = True
    assert user.is_admin is True
    user.is_owner = False

    assert user.is_admin is False
    user.groups = [admin_group]
    assert user.is_admin is True

    user.is_active = False
    assert user.is_admin is False


def test_refresh_token_repr_excludes_secrets() -> None:
    """Test that refresh token representations do not expose secrets."""
    user = models.User(name="Test User", perm_lookup=None)

    refresh_token = models.RefreshToken(
        user=user,
        client_id=None,
        access_token_expiration=timedelta(minutes=30),
        token="synthetic-refresh-token",
        jwt_key="synthetic-jwt-key",
    )

    representation = repr(refresh_token)

    assert "synthetic-refresh-token" not in representation
    assert "synthetic-jwt-key" not in representation


def test_credentials_repr_excludes_sensitive_data() -> None:
    """Test that credential representations do not expose sensitive data."""
    credentials = models.Credentials(
        auth_provider_type="test",
        auth_provider_id=None,
        data={"secret": "synthetic-credential-secret"},
    )

    assert "synthetic-credential-secret" not in repr(credentials)


def test_user_repr_excludes_auth_secrets() -> None:
    """Test that user representations do not expose authentication secrets."""
    user = models.User(name="Test User", perm_lookup=None)

    credentials = models.Credentials(
        auth_provider_type="test",
        auth_provider_id=None,
        data={"secret": "synthetic-credential-secret"},
    )

    refresh_token = models.RefreshToken(
        user=user,
        client_id=None,
        access_token_expiration=timedelta(minutes=30),
        token="synthetic-refresh-token",
        jwt_key="synthetic-jwt-key",
        credential=credentials,
    )

    user.credentials.append(credentials)
    user.refresh_tokens[refresh_token.id] = refresh_token

    representation = repr(user)
    assert "credentials=" not in representation
    assert "refresh_tokens=" not in representation

    assert "synthetic-refresh-token" not in representation
    assert "synthetic-jwt-key" not in representation
    assert "synthetic-credential-secret" not in representation


def test_auth_models_logging_excludes_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that logging auth models does not disclose secrets."""
    user = models.User(name="Test User", perm_lookup=None)

    credentials = models.Credentials(
        auth_provider_type="test",
        auth_provider_id=None,
        data={"secret": "synthetic-credential-secret"},
    )

    refresh_token = models.RefreshToken(
        user=user,
        client_id=None,
        access_token_expiration=timedelta(minutes=30),
        token="synthetic-refresh-token",
        jwt_key="synthetic-jwt-key",
        credential=credentials,
    )

    user.credentials.append(credentials)
    user.refresh_tokens[refresh_token.id] = refresh_token

    logger = logging.getLogger(__name__)

    with caplog.at_level(logging.ERROR):
        logger.error(
            "Test authentication diagnostic: %s %s %s",
            user,
            refresh_token,
            credentials,
        )

    assert "Test authentication diagnostic" in caplog.text
    assert "synthetic-refresh-token" not in caplog.text
    assert "synthetic-jwt-key" not in caplog.text
    assert "synthetic-credential-secret" not in caplog.text
