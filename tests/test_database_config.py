import pytest

from quantara.database import DatabaseConfigurationError, database_url


def test_database_url_accepts_local_development_database() -> None:
    url = database_url(
        {"QUANTARA_DATABASE_URL": "postgresql+psycopg://quantara_app:local@localhost/quantara_dev"}
    )

    assert url.host == "localhost"
    assert url.database == "quantara_dev"


@pytest.mark.parametrize(
    "configured_url",
    [
        None,
        "postgresql+psycopg://user:pass@production.example/quantara_dev",
        "postgresql+psycopg://user:pass@localhost/quantara_prod",
        "sqlite:///quantara_dev.db",
    ],
)
def test_database_url_rejects_missing_or_non_development_targets(
    configured_url: str | None,
) -> None:
    environment = {} if configured_url is None else {"QUANTARA_DATABASE_URL": configured_url}

    with pytest.raises(DatabaseConfigurationError):
        database_url(environment)
