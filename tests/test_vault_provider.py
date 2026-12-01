import base64
import os

import pytest

from backend.config import settings
from security import vault_provider


class FakeKMS:
    def __init__(self):
        self.generated = []
        self.decrypted = []
        self.contexts = {}

    def generate_data_key(self, **kwargs):
        key = os.urandom(32)
        token = base64.b64encode(key).decode()
        self.generated.append(kwargs)
        self.contexts[token] = dict(kwargs["EncryptionContext"])
        return {"Plaintext": key, "CiphertextBlob": token.encode()}

    def decrypt(self, **kwargs):
        token = kwargs["CiphertextBlob"].decode()
        self.decrypted.append(kwargs)
        if self.contexts.get(token) != kwargs["EncryptionContext"]:
            raise ValueError("context mismatch")
        return {"Plaintext": base64.b64decode(token)}

    def describe_key(self, **kwargs):
        return {"KeyMetadata": {"Arn": "arn:aws:kms:us-east-1:1:key/test"}}


@pytest.fixture
def fake_kms(monkeypatch):
    client = FakeKMS()
    monkeypatch.setattr(settings, "VAULT_PROVIDER", "aws-kms")
    monkeypatch.setattr(settings, "AWS_REGION", "us-east-1")
    monkeypatch.setattr(settings, "KMS_KEY_ID", "alias/orqeva-exchange-credentials")
    vault_provider.set_kms_client(client)
    yield client
    vault_provider.set_kms_client(None)


def test_kms_envelope_roundtrip(fake_kms):
    context = {
        "user_id": "u1",
        "exchange": "kraken",
        "connection_id": "c1",
        "field": "api_key",
        "purpose": "exchange-credential",
    }
    payload, meta = vault_provider.encrypt_secret("SECRET-123", context)
    assert payload.startswith(vault_provider.ENVELOPE_PREFIX)
    assert meta["secret_format"] == vault_provider.ENVELOPE_FORMAT
    assert meta["kms_key_arn"] == "alias/orqeva-exchange-credentials"
    assert meta["kms_region"] == "us-east-1"
    assert vault_provider.decrypt_secret(payload, context) == "SECRET-123"
    assert fake_kms.decrypted[0]["EncryptionContext"] == context


def test_kms_context_mismatch_fails_closed(fake_kms):
    context = {
        "user_id": "u1",
        "exchange": "kraken",
        "connection_id": "c1",
        "field": "api_key",
        "purpose": "exchange-credential",
    }
    payload, _ = vault_provider.encrypt_secret("SECRET-123", context)
    with pytest.raises(ValueError):
        vault_provider.decrypt_secret(payload, {**context, "user_id": "u2"})


def test_connection_secret_fields_decrypts_both_values(fake_kms):
    conn = {
        "id": "conn-1",
        "user_id": "user-1",
        "exchange": "kraken",
    }
    key, _ = vault_provider.encrypt_secret(
        "KEY", vault_provider.credential_context(conn, "api_key")
    )
    secret, _ = vault_provider.encrypt_secret(
        "SECRET", vault_provider.credential_context(conn, "api_secret")
    )
    conn.update({"api_key_encrypted": key, "api_secret_encrypted": secret})
    assert vault_provider.connection_secret_fields(conn) == ("KEY", "SECRET")


def test_rewrap_migrates_legacy_secret_to_kms(monkeypatch, fake_kms):
    context = {
        "user_id": "u1",
        "exchange": "kraken",
        "connection_id": "c1",
        "field": "api_key",
        "purpose": "exchange-credential",
    }
    monkeypatch.setattr(settings, "VAULT_PROVIDER", "fernet")
    payload, _ = vault_provider.encrypt_secret("SECRET-123", context)
    monkeypatch.setattr(settings, "VAULT_PROVIDER", "aws-kms")
    wrapped, meta = vault_provider.rewrap_secret(payload, context)
    assert wrapped.startswith(vault_provider.ENVELOPE_PREFIX)
    assert meta["secret_format"] == vault_provider.ENVELOPE_FORMAT
    assert vault_provider.decrypt_secret(wrapped, context) == "SECRET-123"


def test_vault_status_checks_kms_key(fake_kms):
    status = vault_provider.vault_status(check_key=True)
    assert status["provider"] == "aws-kms"
    assert status["region"] == "us-east-1"
    assert status["key_id"] == "alias/orqeva-exchange-credentials"
    assert status["kms_reachable"] is True
    assert status["key_arn"] == "arn:aws:kms:us-east-1:1:key/test"
