import base64
import hashlib
import json
import os
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend.config import settings
from security.security_manager import SecurityManager

ENVELOPE_PREFIX = "orqeva-kms-v1:"
ENVELOPE_FORMAT = "kms-envelope-v1"
LEGACY_FORMAT = "fernet"

_legacy = SecurityManager()
_kms_client: Any | None = None


def set_kms_client(client: Any | None) -> None:
    global _kms_client
    _kms_client = client


def _get_kms_client() -> Any:
    global _kms_client
    if _kms_client is not None:
        return _kms_client
    import boto3

    _kms_client = boto3.client("kms", region_name=settings.AWS_REGION)
    return _kms_client


def credential_context(conn: dict, field: str) -> dict[str, str]:
    return {
        "user_id": str(conn.get("user_id") or ""),
        "exchange": str(conn.get("exchange") or ""),
        "connection_id": str(conn.get("id") or ""),
        "field": field,
        "purpose": "exchange-credential",
    }


def connection_secret_fields(conn: dict) -> tuple[str, str]:
    key = conn.get("api_key_encrypted")
    if not key:
        raise ValueError("stored connection has no api_key_encrypted")
    secret = conn.get("api_secret_encrypted") or ""
    return (
        decrypt_secret(key, credential_context(conn, "api_key")),
        decrypt_secret(secret, credential_context(conn, "api_secret")) if secret else "",
    )


def encrypt_secret(value: str, context: dict[str, str]) -> tuple[str, dict[str, str | None]]:
    metadata: dict[str, str | None] = {
        "secret_format": LEGACY_FORMAT,
        "kms_key_arn": None,
        "kms_region": None,
        "secret_fingerprint": hashlib.sha256((value or "").encode()).hexdigest(),
        "last_rotated_at": None,
    }
    if settings.VAULT_PROVIDER != "aws-kms":
        return _legacy.encrypt_data(value), metadata

    client = _get_kms_client()
    data_key = client.generate_data_key(
        KeyId=settings.KMS_KEY_ID,
        KeySpec="AES_256",
        EncryptionContext=context,
    )
    plaintext_dek = bytearray(data_key["Plaintext"])
    wrapped_dek = bytes(data_key["CiphertextBlob"])
    iv = os.urandom(12)
    aad = json.dumps(context, sort_keys=True, separators=(",", ":")).encode()
    ciphertext = AESGCM(bytes(plaintext_dek)).encrypt(iv, (value or "").encode(), aad)
    plaintext_dek[:] = b"\0" * len(plaintext_dek)
    envelope = {
        "v": 1,
        "provider": "aws-kms",
        "alg": "AES-256-GCM",
        "key_id": settings.KMS_KEY_ID,
        "region": settings.AWS_REGION,
        "wrapped_dek": base64.b64encode(wrapped_dek).decode(),
        "iv": base64.b64encode(iv).decode(),
        "ciphertext": base64.b64encode(ciphertext).decode(),
    }
    payload = ENVELOPE_PREFIX + base64.b64encode(
        json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode()
    ).decode()
    metadata.update({
        "secret_format": ENVELOPE_FORMAT,
        "kms_key_arn": settings.KMS_KEY_ID,
        "kms_region": settings.AWS_REGION,
    })
    return payload, metadata


def decrypt_secret(payload: str, context: dict[str, str]) -> str:
    if not payload.startswith(ENVELOPE_PREFIX):
        return _legacy.decrypt_data(payload)
    try:
        raw = base64.b64decode(payload[len(ENVELOPE_PREFIX):], validate=True)
        envelope = json.loads(raw)
    except Exception as exc:
        raise ValueError("malformed credential envelope") from exc
    if envelope.get("v") != 1 or envelope.get("provider") != "aws-kms":
        raise ValueError("unsupported credential envelope")
    if envelope.get("alg") != "AES-256-GCM":
        raise ValueError("unsupported credential cipher")
    if envelope.get("context") and envelope["context"] != context:
        raise ValueError("credential context mismatch")
    client = _get_kms_client()
    unwrapped = client.decrypt(
        CiphertextBlob=base64.b64decode(envelope["wrapped_dek"], validate=True),
        EncryptionContext=context,
    )
    plaintext_dek = bytearray(unwrapped["Plaintext"])
    iv = base64.b64decode(envelope["iv"], validate=True)
    ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
    aad = json.dumps(context, sort_keys=True, separators=(",", ":")).encode()
    try:
        value = AESGCM(bytes(plaintext_dek)).decrypt(iv, ciphertext, aad)
    except Exception as exc:
        raise ValueError("credential decryption failed") from exc
    finally:
        plaintext_dek[:] = b"\0" * len(plaintext_dek)
    return value.decode()


def rewrap_secret(payload: str, context: dict[str, str]) -> tuple[str, dict[str, str | None]]:
    return encrypt_secret(decrypt_secret(payload, context), context)


def vault_status(check_key: bool = False) -> dict[str, Any]:
    provider = (settings.VAULT_PROVIDER or "fernet").strip()
    status: dict[str, Any] = {
        "provider": provider,
        "region": settings.AWS_REGION,
        "key_id": settings.KMS_KEY_ID if provider == "aws-kms" else None,
        "configured": provider in ("fernet", "aws-kms"),
    }
    if provider != "aws-kms" or not check_key:
        return status
    try:
        key = _get_kms_client().describe_key(KeyId=settings.KMS_KEY_ID)
        status.update({
            "kms_reachable": True,
            "key_arn": (key.get("KeyMetadata") or {}).get("Arn"),
        })
    except Exception as exc:
        status.update({"kms_reachable": False, "error": str(exc)[:200]})
    return status
