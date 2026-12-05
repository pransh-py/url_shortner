"""Finite runtime budgets. Local credentials and service-specific limits live elsewhere."""

from pydantic import Field, SecretStr, field_validator, model_validator

from url_shortener.profile import ProfileSettings


class RuntimeSettings(ProfileSettings):
    ip_hash_key: SecretStr = Field(min_length=32, repr=False)
    trusted_proxy_cidrs: tuple[str, ...] = ("127.0.0.1/32", "::1/128")
    pool_max_waiting: int = Field(default=50, ge=0, le=200)
    pool_acquire_timeout: float = Field(default=0.1, gt=0, le=0.1)
    pool_close_timeout: float = Field(default=5, gt=0, le=5)
    redis_timeout: float = Field(default=0.05, gt=0, le=0.05)
    redis_max_connections: int = Field(default=50, ge=1, le=200)
    redis_failure_threshold: int = Field(default=5, ge=1, le=100)
    redis_open_seconds: float = Field(default=15, gt=0, le=60)
    admission_limit: int = Field(default=50, ge=1, le=1000)
    request_deadline: float = Field(default=3, gt=0.1, le=3)
    callback_deadline: float = Field(default=8, ge=1, le=8)
    readiness_deadline: float = Field(default=0.8, gt=0.1, le=0.8)
    uvicorn_concurrency: int = Field(default=64, ge=2, le=2048)
    uvicorn_graceful_seconds: int = Field(default=10, ge=1, le=10)
    api_shutdown_seconds: float = Field(default=20, gt=0, le=20)
    metrics_interval: float = Field(default=60, ge=1, le=300)

    @field_validator("ip_hash_key")
    @classmethod
    def meaningful_key(cls, value):
        if len(value.get_secret_value().encode()) < 32 or not value.get_secret_value().strip():
            raise ValueError("IP hashing requires a private key of at least32bytes")
        return value

    redis_cache_username: SecretStr | None = Field(default=None, repr=False)
    redis_cache_password: SecretStr | None = Field(default=None, repr=False)
    redis_limits_username: SecretStr | None = Field(default=None, repr=False)
    redis_limits_password: SecretStr | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def dependency_boundaries(self):
        from ipaddress import ip_network

        networks = tuple(ip_network(value) for value in self.trusted_proxy_cidrs)
        if self.environment == "local":
            if len(networks) > 16 or any(not network.is_loopback for network in networks):
                raise ValueError("Local proxy trust requires explicit loopback CIDRs")
        elif (
            len(networks) != 1
            or networks[0].version != 4
            or networks[0].prefixlen != 32
            or not any(
                networks[0].subnet_of(ip_network(private))
                for private in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            )
            or networks[0].is_loopback
            or networks[0].is_link_local
        ):
            raise ValueError("Production trusts exactly one private IPv4 Caddy address (/32)")
        self.trusted_proxy_cidrs = tuple(str(network) for network in networks)
        for kind in ("cache", "limits"):
            username = getattr(self, f"redis_{kind}_username")
            password = getattr(self, f"redis_{kind}_password")
            if (username is None) != (password is None):
                raise ValueError("Redis username and password must be supplied together")
            if self.environment == "production" and (
                username is None
                or not username.get_secret_value()
                or password is None
                or len(password.get_secret_value()) < 32
            ):
                raise ValueError("Production requires Redis accounts and passwords")
        return self

    @model_validator(mode="after")
    def finite_budgets(self):
        if self.admission_limit >= self.uvicorn_concurrency:
            raise ValueError("Application admission must leave room below the server backstop")
        if self.readiness_deadline > self.request_deadline:
            raise ValueError("Readiness must fit the request deadline")
        if self.uvicorn_graceful_seconds + self.pool_close_timeout > self.api_shutdown_seconds:
            raise ValueError("HTTP and pool drain must fit the total shutdown budget")
        return self
