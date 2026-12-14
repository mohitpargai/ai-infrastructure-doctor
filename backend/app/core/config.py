from __future__ import annotations

import ipaddress
import logging
import secrets
import socket
from functools import lru_cache
from typing import Literal

from cryptography.fernet import Fernet
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    """Application configuration. Environment variables win over .env files."""

    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "AI Infrastructure Doctor"
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    docs_enabled: bool = True

    database_url: str = "postgresql+asyncpg://postgres@127.0.0.1:55432/ai_infra_doctor"

    jwt_secret: str = ""
    secret_encryption_key: str = ""
    jwt_issuer: str = "ai-infrastructure-doctor"
    jwt_audience: str = "aid-api"
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 30
    refresh_cookie_name: str = "aid_refresh"
    refresh_cookie_path: str = "/api/v1/auth"
    cookie_secure: bool = False
    frontend_origin: str = "http://localhost:5173"
    cors_extra_origins: str = ""
    # Comma-separated CIDRs of reverse proxies whose X-Forwarded-For header is
    # trusted. Empty means X-Forwarded-For is ignored entirely.
    trusted_proxy_ips: str = ""

    login_rate_limit_attempts: int = 5
    login_rate_limit_window_seconds: int = 300
    max_request_bytes: int = 1_000_000

    ssrf_allowed_ports: str = "80,443"
    ssrf_allow_private_networks: bool = False
    ssrf_allow_single_label_hosts: bool = False
    ssrf_max_redirects: int = 5
    ssrf_connect_timeout_seconds: float = 5.0
    ssrf_read_timeout_seconds: float = 10.0
    ssrf_total_timeout_seconds: float = 25.0
    ssrf_max_body_bytes: int = 2_097_152
    user_agent: str = "AIInfrastructureDoctor/0.1 (+https://github.com/mohitunii/ai-infrastructure-doctor)"

    diagnostic_concurrency: int = 6
    diagnostic_availability_samples: int = 3
    diagnostic_retain_runs_days: int = 90
    retention_days: int = 14

    monitor_min_interval_seconds: int = 60
    monitor_failure_threshold: int = 3

    worker_poll_seconds: float = 2.0
    worker_heartbeat_seconds: int = 10

    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 45.0
    llm_max_input_chars: int = 14_000
    llm_max_output_tokens: int = 1_200
    allow_private_llm_endpoints: bool = False
    llm_pricing_json: str = ""

    allowed_hosts: str = "*"

    @field_validator("frontend_origin")
    @classmethod
    def _strip_origin(cls, value: str) -> str:
        return value.strip().rstrip("/")

    @field_validator("log_level")
    @classmethod
    def _upper_level(cls, value: str) -> str:
        value = value.upper()
        if value not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR or CRITICAL")
        return value

    @field_validator("secret_encryption_key")
    @classmethod
    def _valid_fernet(cls, value: str) -> str:
        if value:
            try:
                Fernet(value.encode())
            except Exception as exc:  # noqa: BLE001 - surface a clear config error
                raise ValueError("SECRET_ENCRYPTION_KEY must be a valid Fernet key") from exc
        return value

    @field_validator("access_token_ttl_minutes")
    @classmethod
    def _ttl(cls, value: int) -> int:
        if not 1 <= value <= 1440:
            raise ValueError("ACCESS_TOKEN_TTL_MINUTES must be between 1 and 1440")
        return value

    @model_validator(mode="after")
    def _environment_policy(self) -> "Settings":
        if not self.database_url.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use postgresql+asyncpg://")

        ports = self.allowed_ports
        if not ports:
            raise ValueError("SSRF_ALLOWED_PORTS must contain at least one port")

        if self.environment == "production":
            problems: list[str] = []
            if len(self.jwt_secret) < 32:
                problems.append("JWT_SECRET must be at least 32 characters")
            if not self.secret_encryption_key:
                problems.append("SECRET_ENCRYPTION_KEY is required")
            if not self.frontend_origin.startswith("https://"):
                problems.append("FRONTEND_ORIGIN must use https in production")
            if not self.cookie_secure:
                problems.append("COOKIE_SECURE must be true in production")
            if self.ssrf_allow_private_networks:
                problems.append("SSRF_ALLOW_PRIVATE_NETWORKS must be false in production")
            if self.ssrf_allow_single_label_hosts:
                problems.append("SSRF_ALLOW_SINGLE_LABEL_HOSTS must be false in production")
            if self.allow_private_llm_endpoints:
                problems.append("ALLOW_PRIVATE_LLM_ENDPOINTS must be false in production")
            if self.allowed_hosts.strip() in {"", "*"}:
                problems.append(
                    "ALLOWED_HOSTS must list explicit trusted hostnames in production"
                )
            if self.docs_enabled:
                problems.append("DOCS_ENABLED must be false in production")
            # Validate CIDRs at startup rather than on the first request.
            self.trusted_proxy_networks
            if problems:
                raise ValueError("; ".join(problems))
        else:
            # Convenient, safe-enough local defaults. Tokens are invalidated on restart if
            # these are generated, which is acceptable for development and tests.
            if not self.jwt_secret:
                self.jwt_secret = secrets.token_urlsafe(48)
                logger.warning("JWT_SECRET is unset; generated an ephemeral development secret")
            if not self.secret_encryption_key:
                self.secret_encryption_key = Fernet.generate_key().decode()
                logger.warning(
                    "SECRET_ENCRYPTION_KEY is unset; generated an ephemeral development key"
                )
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def allowed_ports(self) -> tuple[int, ...]:
        result: list[int] = []
        for raw in self.ssrf_allowed_ports.split(","):
            raw = raw.strip()
            if not raw:
                continue
            try:
                port = int(raw)
            except ValueError as exc:
                raise ValueError(f"Invalid port in SSRF_ALLOWED_PORTS: {raw!r}") from exc
            if not 1 <= port <= 65535:
                raise ValueError(f"Port out of range in SSRF_ALLOWED_PORTS: {port}")
            result.append(port)
        return tuple(sorted(set(result)))

    @property
    def cors_origins(self) -> list[str]:
        origins = [self.frontend_origin]
        origins.extend(
            item.strip().rstrip("/")
            for item in self.cors_extra_origins.split(",")
            if item.strip()
        )
        return list(dict.fromkeys(origins))

    @property
    def allowed_hosts_list(self) -> list[str]:
        hosts = [item.strip() for item in self.allowed_hosts.split(",") if item.strip()]
        return hosts or ["*"]

    @property
    def trusted_proxy_networks(
        self,
    ) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
        networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for raw in self.trusted_proxy_ips.split(","):
            value = raw.strip()
            if not value:
                continue
            try:
                networks.append(ipaddress.ip_network(value, strict=False))
            except ValueError as exc:
                raise ValueError(
                    f"TRUSTED_PROXY_IPS contains an invalid CIDR: {value!r}"
                ) from exc
        return tuple(networks)

    @property
    def worker_name(self) -> str:
        return f"{socket.gethostname()}-{__import__('os').getpid()}"

    @property
    def llm_pricing(self) -> dict[str, dict[str, float]]:
        if not self.llm_pricing_json.strip():
            return {}
        import json

        try:
            raw = json.loads(self.llm_pricing_json)
        except json.JSONDecodeError as exc:
            raise ValueError("LLM_PRICING_JSON is not valid JSON") from exc
        if not isinstance(raw, dict):
            raise ValueError("LLM_PRICING_JSON must be an object keyed by model")
        table: dict[str, dict[str, float]] = {}
        for model, prices in raw.items():
            if not isinstance(prices, dict):
                raise ValueError(f"Pricing for {model!r} must be an object")
            entry: dict[str, float] = {}
            for key in ("input_per_million", "output_per_million"):
                value = prices.get(key, 0)
                if not isinstance(value, (int, float)) or value < 0:
                    raise ValueError(f"Pricing {key} for {model!r} must be a non-negative number")
                entry[key] = float(value)
            table[str(model)] = entry
        return table


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def clear_settings_cache() -> None:
    get_settings.cache_clear()
