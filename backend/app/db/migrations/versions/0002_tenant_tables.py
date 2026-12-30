"""Add tenant tables, row-level security and the restricted app role."""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Roles belong to the whole server, so another database may have created it already.
# It cannot log in until app/db/set_app_password.py gives it a password.
CREATE_ROLE = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'customer_care_app') THEN
        CREATE ROLE customer_care_app
            NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
    END IF;
END
$$
"""

# Foreign key checks skip row-level security. Keys between tenant-owned tables therefore
# include tenant_id, so a row cannot point at another tenant's row.
CREATE_TABLES = """
CREATE TABLE tenants (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    created_at timestamptz NOT NULL DEFAULT now(),
    name text NOT NULL
);

CREATE TABLE documents (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    tenant_id uuid NOT NULL REFERENCES tenants (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    name text NOT NULL,
    content_hash text NOT NULL,
    version integer NOT NULL,
    effective_date date,
    status text NOT NULL CHECK (status IN ('processing', 'active', 'superseded', 'failed')),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, name, version)
);
CREATE UNIQUE INDEX documents_active_hash_key
    ON documents (tenant_id, content_hash) WHERE status = 'active';

CREATE TABLE chunks (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    tenant_id uuid NOT NULL REFERENCES tenants (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    document_id uuid NOT NULL,
    position integer NOT NULL,
    section text,
    page integer,
    content text NOT NULL,
    embedding vector(1024) NOT NULL,
    embedding_model text NOT NULL,
    UNIQUE (tenant_id, document_id, position),
    FOREIGN KEY (tenant_id, document_id) REFERENCES documents (tenant_id, id)
);

CREATE TABLE conversations (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    tenant_id uuid NOT NULL REFERENCES tenants (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, id)
);

CREATE TABLE messages (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    tenant_id uuid NOT NULL REFERENCES tenants (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    conversation_id uuid NOT NULL,
    role text NOT NULL CHECK (role IN ('customer', 'assistant', 'staff')),
    content text NOT NULL,
    FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations (tenant_id, id)
);
CREATE INDEX messages_conversation_idx ON messages (tenant_id, conversation_id, created_at);

CREATE TABLE tickets (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    tenant_id uuid NOT NULL REFERENCES tenants (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    conversation_id uuid NOT NULL,
    reason text NOT NULL,
    summary text NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations (tenant_id, id)
);
CREATE INDEX tickets_conversation_idx ON tickets (tenant_id, conversation_id);

-- One row per model call. Step and result are short labels, never message text.
CREATE TABLE usage (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    tenant_id uuid NOT NULL REFERENCES tenants (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    conversation_id uuid,
    step varchar(50) NOT NULL,
    model text NOT NULL,
    prompt_version varchar(50),
    input_tokens integer NOT NULL,
    output_tokens integer NOT NULL,
    latency_ms integer NOT NULL,
    chunk_ids uuid[] NOT NULL DEFAULT '{}',
    result varchar(50) NOT NULL,
    FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations (tenant_id, id)
);
CREATE INDEX usage_conversation_idx ON usage (tenant_id, conversation_id);
"""

TENANT_OWNED = ("documents", "chunks", "conversations", "messages", "tickets", "usage")

# With no tenant set this is NULL, which matches no rows. A reused connection reports an
# empty string instead of NULL, hence NULLIF.
CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(CREATE_ROLE)
    op.execute("GRANT USAGE ON SCHEMA public TO customer_care_app")
    op.execute(CREATE_TABLES)

    # Read only: tenants are created through the migration URL.
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_isolation ON tenants USING (id = {CURRENT_TENANT})")
    op.execute("GRANT SELECT ON tenants TO customer_care_app")

    # No default privileges: a new table stays unreadable until its migration adds these.
    for table in TENANT_OWNED:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO customer_care_app")


def downgrade() -> None:
    op.execute("DROP TABLE usage, tickets, messages, conversations, chunks, documents, tenants")
    # The role stays, because other databases on this server may use it.
    op.execute("REVOKE USAGE ON SCHEMA public FROM customer_care_app")
