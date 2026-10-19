"""Shared isolated PostgreSQL fixture; never migrate the development database."""

from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from url_shortener.config import load_settings


@pytest.fixture
def app_db():
    settings = load_settings()
    secret = Path(__file__).resolve().parents[2] / ".local/secrets/pg_superuser_password"
    try:
        admin_password = secret.read_text().strip()
    except OSError:
        raise pytest.fail.Exception(
            "integration prerequisite missing: run bootstrap and start Compose", pytrace=False
        ) from None
    try:
        admin = psycopg.connect(
            host=settings.pg_host,
            port=settings.pg_port,
            dbname="postgres",
            user="postgres",
            password=admin_password,
            autocommit=True,
            connect_timeout=2,
        )
    except Exception as error:
        raise pytest.fail.Exception(
            f"admin connection failed ({type(error).__name__})", pytrace=False
        ) from None

    name = f"urlshort_test_{uuid4().hex}"
    assert name.startswith("urlshort_test_") and name != settings.pg_db
    connection, created = None, False
    try:
        try:
            admin.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(name),
                    sql.Identifier(settings.pg_user),
                )
            )
            created = True
            connection = psycopg.connect(
                host=settings.pg_host,
                port=settings.pg_port,
                dbname=name,
                user=settings.pg_user,
                password=settings.pg_password.get_secret_value(),
                autocommit=True,
                connect_timeout=2,
            )
        except Exception as error:
            raise pytest.fail.Exception(
                f"test database setup failed ({type(error).__name__})", pytrace=False
            ) from None
        yield connection, settings.model_copy(update={"pg_db": name})
    finally:
        if connection is not None:
            connection.close()
        try:
            if created:
                admin.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                        sql.Identifier(name),
                    )
                )
        finally:
            admin.close()
