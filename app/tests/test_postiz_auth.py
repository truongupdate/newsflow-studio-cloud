from __future__ import annotations

from app.social_manager.auth import (
    DEFAULT_BASE_URL,
    ApiKeyAuth,
    OAuth2Auth,
    PostizCredentials,
    PostizCredentialStore,
    mask_secret,
)


def test_api_key_auth_header_has_no_bearer_prefix():
    auth = ApiKeyAuth("my-secret-key")
    header = auth.auth_header()
    assert header == {"Authorization": "my-secret-key"}
    assert "Bearer" not in header["Authorization"]


def test_oauth_auth_header_passes_token_verbatim():
    auth = OAuth2Auth("pos_abcdef123456")
    assert auth.auth_header() == {"Authorization": "pos_abcdef123456"}


def test_credentials_prefers_oauth_over_api_key():
    creds = PostizCredentials(api_key="key", oauth_token="pos_token")
    assert isinstance(creds.build_auth(), OAuth2Auth)
    assert creds.build_auth().token == "pos_token"

    creds_no_oauth = PostizCredentials(api_key="key")
    assert isinstance(creds_no_oauth.build_auth(), ApiKeyAuth)


def test_mask_secret_hides_value():
    assert mask_secret("supersecretvalue").startswith("su***")
    assert mask_secret("supersecretvalue").endswith("ue")
    assert mask_secret("ab") == "***"
    assert mask_secret("") == ""
    assert mask_secret(None) == ""


def test_masked_credentials_never_expose_raw_secrets():
    creds = PostizCredentials(
        api_key="key-1234567890",
        oauth_token="pos_0987654321",
        client_secret="pcs_secret_value",
    )
    masked = creds.masked()
    assert "key-1234567890" not in str(masked)
    assert "pos_0987654321" not in str(masked)
    assert "pcs_secret_value" not in str(masked)


def test_credential_store_round_trip_isolated_env(tmp_path):
    env_file = tmp_path / ".env"
    store = PostizCredentialStore(env_path=env_file)

    store.save_api_key("api-key-xyz", base_url="https://self.host/api/public/v1")
    loaded = store.load()
    assert loaded.api_key == "api-key-xyz"
    assert loaded.base_url == "https://self.host/api/public/v1"
    # Raw secret is written but the file is the isolated temp one.
    assert env_file.exists()


def test_credential_store_save_oauth_and_clear(tmp_path):
    env_file = tmp_path / ".env"
    store = PostizCredentialStore(env_path=env_file)

    store.save_oauth_token("pos_token_abc")
    assert store.load().oauth_token == "pos_token_abc"

    store.clear()
    after = store.load()
    assert after.oauth_token == ""
    assert after.api_key == ""
    # base_url default restored when unset.
    assert after.base_url == DEFAULT_BASE_URL
