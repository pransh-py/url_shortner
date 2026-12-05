"""Explicit local SQS configuration; never discover a developer's AWS credentials."""

import ipaddress
import os
import re
from urllib.parse import urlsplit

import boto3
import botocore.session
from botocore.config import Config
from botocore.credentials import (
    CredentialResolver,
    DeferredRefreshableCredentials,
    InstanceMetadataProvider,
)
from botocore.exceptions import CredentialRetrievalError
from botocore.httpsession import URLLib3Session
from botocore.utils import InstanceMetadataFetcher
from pydantic import Field, SecretStr, model_validator

from url_shortener.profile import ProfileSettings


class QueueSettings(ProfileSettings):
    queue_endpoint: str | None = None
    queue_url: str | None = None
    queue_region: str = "us-east-1"
    queue_access_key: SecretStr | None = Field(default=None, repr=False)
    queue_secret_key: SecretStr | None = Field(default=None, repr=False)
    queue_connect_timeout: float = Field(default=1.0, gt=0, le=1)
    queue_control_timeout: float = Field(default=2.0, gt=0, le=2)

    @model_validator(mode="after")
    def local_queue(self):
        if self.environment == "production":
            match = re.fullmatch(
                r"https://sqs\.([a-z0-9-]+)\.amazonaws\.com/(\d{12})/([A-Za-z0-9_-]{1,80})",
                self.queue_url or "",
            )
            if (
                self.queue_endpoint is not None
                or not match
                or "queue_region" not in self.model_fields_set
                or match[1] != self.queue_region
                or self.queue_access_key is not None
                or self.queue_secret_key is not None
            ):
                raise ValueError("Production requires a regional HTTPS queue and instance role")
            return self
        if (self.queue_endpoint is None) != (self.queue_url is None):
            raise ValueError("Queue endpoint and URL must be set together")
        for value in (self.queue_endpoint, self.queue_url):
            if value is None:
                continue
            try:
                parsed = urlsplit(value)
                local = ipaddress.ip_address(parsed.hostname or "").is_loopback
                if (
                    not local
                    or parsed.scheme != "http"
                    or parsed.username is not None
                    or parsed.password is not None
                    or parsed.query
                    or parsed.fragment
                    or not parsed.port
                ):
                    raise ValueError
            except ValueError:
                raise ValueError("The local queue must use an HTTP loopback endpoint") from None
        if (
            self.queue_endpoint
            and urlsplit(self.queue_endpoint).netloc != urlsplit(self.queue_url).netloc
        ):
            raise ValueError("Queue URL must belong to the configured local endpoint")
        for key in (self.queue_access_key, self.queue_secret_key):
            if key is not None and not key.get_secret_value().startswith("local-fake-"):
                raise ValueError("Local queue credentials must be explicitly fake")
        return self


class DeferredInstanceRole(InstanceMetadataProvider):
    """Client construction stays offline; only the publisher/worker signer asks IMDS."""

    def load(self):
        def refresh():
            metadata = self._role_fetcher.retrieve_iam_role_credentials()
            if not metadata:
                raise CredentialRetrievalError(
                    provider=self.METHOD, error_msg="No instance metadata credentials available"
                )
            return metadata

        return DeferredRefreshableCredentials(refresh_using=refresh, method=self.METHOD)


def instance_role_provider():
    fetcher = InstanceMetadataFetcher(
        timeout=1.0,
        num_attempts=1,
        env={},
        config={"ec2_metadata_v1_disabled": True},
    )
    # Botocore has no public IMDS proxy option. Keep this version-bounded seam
    # covered: neither proxy environment nor IMDS endpoint variables are authority.
    fetcher._session.close()
    fetcher._session = URLLib3Session(timeout=1.0, proxies={})
    return DeferredInstanceRole(iam_role_fetcher=fetcher)


def production_session():
    if any(name.upper().startswith("AWS_") for name in os.environ):
        raise ValueError("Production SQS forbids AWS environment overrides (values withheld)")
    session = botocore.session.Session()
    session.set_config_variable("config_file", os.devnull)
    session.set_config_variable("credentials_file", os.devnull)
    session.register_component(
        "credential_provider", CredentialResolver([instance_role_provider()])
    )
    return session


def sqs_client(settings, *, receive=False):
    if settings.environment == "production":
        return production_session().create_client(
            "sqs",
            region_name=settings.queue_region,
            verify=True,
            config=Config(
                connect_timeout=settings.queue_connect_timeout,
                read_timeout=settings.worker_receive_timeout
                if receive
                else settings.queue_control_timeout,
                retries={"total_max_attempts": 1, "mode": "standard"},
                max_pool_connections=2,
                ignore_configured_endpoint_urls=True,
                proxies={},
                use_fips_endpoint=False,
                use_dualstack_endpoint=False,
            ),
        )
    if not settings.queue_endpoint:
        raise ValueError("No local queue configured")
    sdk_session = botocore.session.Session()
    sdk_session.set_config_variable("config_file", os.devnull)
    sdk_session.set_config_variable("credentials_file", os.devnull)
    session = boto3.Session(
        botocore_session=sdk_session,
        aws_access_key_id=(
            settings.queue_access_key.get_secret_value()
            if settings.queue_access_key
            else "local-fake-access"
        ),
        aws_secret_access_key=(
            settings.queue_secret_key.get_secret_value()
            if settings.queue_secret_key
            else "local-fake-secret"
        ),
        region_name=settings.queue_region,
    )
    client = session.client(
        "sqs",
        endpoint_url=settings.queue_endpoint,
        config=Config(
            connect_timeout=settings.queue_connect_timeout,
            read_timeout=settings.worker_receive_timeout
            if receive
            else settings.queue_control_timeout,
            retries={"total_max_attempts": 1, "mode": "standard"},
            max_pool_connections=2,
        ),
    )
    if session.get_credentials().method != "explicit":
        client.close()
        raise RuntimeError("Queue credentials must be explicit")
    return client
