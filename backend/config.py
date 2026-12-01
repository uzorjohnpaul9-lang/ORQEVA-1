import os
import sys
from pathlib import Path
from pydantic import model_validator
from pydantic_settings import BaseSettings
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

# Legacy / tutorial SMTP names seen in the wild. Without these an operator can
# have a fully configured mailbox that the app silently ignores.
_SMTP_ALIASES = {
    "SMTP_HOST": ("SMTP_SERVER", "MAIL_HOST"),
    "SMTP_USER": ("SENDER_EMAIL", "EMAIL_USER", "MAIL_USER"),
    "SMTP_PASSWORD": ("SENDER_PASSWORD", "EMAIL_PASSWORD", "MAIL_PASSWORD"),
    "SMTP_FROM": ("SENDER_FROM", "EMAIL_FROM"),
}


class Settings(BaseSettings):
    APP_NAME: str = "ORQEVA"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = True

    # Supabase is the database + auth provider. Keys from the dashboard:
    #   Settings -> API Keys. Use the NEW publishable + secret keys.
    #   publishable (sb_publishable_...) -> SUPABASE_PUBLISHABLE_KEY (low-priv, anon+RLS)
    #   secret      (sb_secret_...)      -> SUPABASE_SECRET_KEY      (server-only, BYPASSRLS)
    # Legacy JWT-based keys kept as fallbacks so projects that haven't migrated yet
    # (anon/service_role) keep working. See https://supabase.com/docs/guides/getting-started/api-keys
    SUPABASE_URL: str = os.getenv("SUPABASE_URL", "")
    SUPABASE_PUBLISHABLE_KEY: str = os.getenv(
        "SUPABASE_PUBLISHABLE_KEY", os.getenv("SUPABASE_ANON_KEY", "")
    )
    SUPABASE_SECRET_KEY: str = os.getenv(
        "SUPABASE_SECRET_KEY", os.getenv("SUPABASE_SERVICE_KEY", "")
    )
    # Only used for Legacy HS256 local token verification. NOT required.
    # Modern verification is server-side via client.auth.get_user(token) / JWKS.
    SUPABASE_JWT_SECRET: str = os.getenv("SUPABASE_JWT_SECRET", "")

    SECRET_KEY: str = os.getenv("SECRET_KEY", "dev-secret-change-in-production")
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 hours

    CORS_ORIGINS: list[str] | None = None
    # Regex for origins that can't be enumerated ahead of time - Cloudflare Pages
    # serves every deployment and preview at its own <hash>.orqeva.pages.dev URL.
    # Only the canonical origin is pinned in CORS_ORIGINS; this covers the rest.
    CORS_ORIGIN_REGEX: str | None = os.getenv(
        "CORS_ORIGIN_REGEX", r"https://[a-z0-9-]+\.orqeva\.pages\.dev"
    )

    @model_validator(mode="before")
    @classmethod
    def _smtp_aliases(cls, values):
        """Map common non-standard SMTP env names onto the canonical fields."""
        for canonical, aliases in _SMTP_ALIASES.items():
            if values.get(canonical):
                continue
            for alias in aliases:
                value = values.get(alias) or os.getenv(alias)
                if value:
                    values[canonical] = value
                    break
        return values

    @model_validator(mode="before")
    @classmethod
    def _parse_cors(cls, values):
        """Accept a JSON array or the conventional comma-separated list.

        Comma-separated is what most operators reach for first; rejecting it made
        a fresh deploy fail at startup with a pydantic validation error.
        """
        origins = values.get("CORS_ORIGINS")
        if isinstance(origins, str):
            raw = origins.strip()
            if raw.startswith("["):
                import json

                try:
                    values["CORS_ORIGINS"] = json.loads(raw)
                except json.JSONDecodeError:
                    values["CORS_ORIGINS"] = [
                        o.strip() for o in raw.strip("[]").split(",") if o.strip()
                    ]
            else:
                values["CORS_ORIGINS"] = [o.strip() for o in raw.split(",") if o.strip()]
        return values

    # Email (any SMTP provider: Gmail app-password, Resend SMTP, Brevo...)
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "ORQEVA <no-reply@orqeva.com>"
    APP_BASE_URL: str = "http://localhost:3000"
    # Public frontend origin for post-payment redirects and user-facing links
    # (reset emails, billing return). Webhooks must keep targeting APP_BASE_URL.
    # Empty = fall back to APP_BASE_URL (single-origin deployments).
    FRONTEND_BASE_URL: str = ""
    # Where support tickets are announced (optional). Empty = no email notify.
    SUPPORT_EMAIL: str = os.getenv("SUPPORT_EMAIL", "")

    VAULT_PROVIDER: str = os.getenv("VAULT_PROVIDER", "fernet")
    AWS_REGION: str = os.getenv("AWS_REGION", "us-east-1")
    KMS_KEY_ID: str = os.getenv("KMS_KEY_ID", "alias/orqeva-exchange-credentials")

    # Exness live routing: the backend calls the self-hosted MT5 bridge (bridge/).
    # Empty URL/token = the Exness adapter reports "not configured" instead of
    # silently failing. Server is only a fallback for bare-login credentials.
    EXNESS_BRIDGE_URL: str = os.getenv("EXNESS_BRIDGE_URL", "")
    EXNESS_BRIDGE_TOKEN: str = os.getenv("EXNESS_BRIDGE_TOKEN", "")
    EXNESS_MT5_SERVER: str = os.getenv("EXNESS_MT5_SERVER", "")

    MT5_BRIDGE_URL: str = os.getenv("MT5_BRIDGE_URL", "")
    MT5_BRIDGE_TOKEN: str = os.getenv("MT5_BRIDGE_TOKEN", "")
    MT5_DEFAULT_SERVER: str = os.getenv("MT5_DEFAULT_SERVER", "")

    IBKR_BRIDGE_URL: str = os.getenv("IBKR_BRIDGE_URL", "")
    IBKR_BRIDGE_TOKEN: str = os.getenv("IBKR_BRIDGE_TOKEN", "")
    IBKR_ACCOUNT_ID: str = os.getenv("IBKR_ACCOUNT_ID", "")

    # Error tracking (optional). Empty = Sentry disabled.
    SENTRY_DSN: str = os.getenv("SENTRY_DSN", "")
    # Force Sentry on even under pytest (1/true/yes/on).
    SENTRY_FORCE: str = os.getenv("SENTRY_FORCE", "")

    @property
    def sentry_active(self) -> bool:
        """True when Sentry should be initialised.

        Disabled automatically under pytest so the suite's intentional error
        tests don't spam a live Sentry project. SENTRY_FORCE=1 overrides.
        """
        if not self.SENTRY_DSN:
            return False
        if self.SENTRY_FORCE.lower() in ("1", "true", "yes", "on"):
            return True
        if os.getenv("PYTEST_CURRENT_TEST"):
            return False
        return "pytest" not in sys.modules

    @model_validator(mode="after")
    def _validate_supabase(self):
        missing = [
            name
            for name in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "SUPABASE_SECRET_KEY")
            if not getattr(self, name)
        ]
        if missing:
            import warnings

            warnings.warn(
                "Supabase not configured - set SUPABASE_URL, SUPABASE_SERVICE_KEY and "
                f"SUPABASE_ANON_KEY in .env (missing: {', '.join(missing)}). "
                "All database/auth calls will fail until this is done.",
                stacklevel=1,
            )
        return self

    class Config:
        env_file = ".env"
        extra = "ignore"


settings = Settings()


def frontend_base() -> str:
    """Public origin for user-facing links (billing redirects, reset emails).

    Falls back to APP_BASE_URL so single-origin deployments keep working.
    Always call this for anything a *browser* is sent to; keep APP_BASE_URL
    for webhook/callback URLs that a *gateway* must call back on.
    """
    return (settings.FRONTEND_BASE_URL or settings.APP_BASE_URL or "").rstrip("/")