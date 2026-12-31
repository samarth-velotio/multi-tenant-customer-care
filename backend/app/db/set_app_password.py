"""Let the app's database role log in, using the password from DATABASE_URL.

Run by "make db" after the migrations, which create the role. Safe to rerun.
"""

from psycopg import connect, sql
from sqlalchemy import make_url

from app.config import DatabaseSettings, MigrationSettings

APP_ROLE = "customer_care_app"


def set_app_password(database_url: str, migration_database_url: str) -> None:
    app = make_url(database_url)
    if app.username != APP_ROLE or not app.password:
        raise SystemExit(
            f"DATABASE_URL must connect as {APP_ROLE}, with a password. See .env.example."
        )

    owner = make_url(migration_database_url).set(drivername="postgresql")
    with connect(owner.render_as_string(hide_password=False)) as connection:
        # Hashed here, so the password itself cannot end up in the server's logs.
        password = connection.pgconn.encrypt_password(
            app.password.encode(), APP_ROLE.encode(), b"scram-sha-256"
        ).decode()
        connection.execute(
            sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(APP_ROLE), sql.Literal(password)
            )
        )


if __name__ == "__main__":
    set_app_password(
        DatabaseSettings().database_url.get_secret_value(),
        MigrationSettings().migration_database_url.get_secret_value(),
    )
