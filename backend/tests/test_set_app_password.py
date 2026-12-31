import pytest

from app.db.set_app_password import set_app_password


@pytest.mark.parametrize("login", ["postgres:postgres", "customer_care_app"])
def test_refuses_another_role_or_a_missing_password(login: str) -> None:
    # Nothing listens on port 1, so trying to connect would raise a different error.
    with pytest.raises(SystemExit, match="must connect as customer_care_app"):
        set_app_password(
            f"postgresql+psycopg://{login}@127.0.0.1:1/x", "postgresql://127.0.0.1:1/x"
        )
