"""Phase 2: apps from GitHub (columns on apps + app_releases). Safe to re-run: every step checks first.

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"

NEW_COLUMNS = [
    sa.Column("token_enc", sa.Text(), nullable=True),
    sa.Column("current_release", sa.String(length=40), nullable=False, server_default=""),
    sa.Column("status", sa.String(length=12), nullable=False, server_default="idle"),
    sa.Column("status_detail", sa.String(length=300), nullable=False, server_default=""),
    sa.Column("installing_since", sa.DateTime(), nullable=True),
]


def upgrade():
    offline = op.get_context().as_sql  # `alembic upgrade head --sql`: cannot inspect, emit everything
    insp = None if offline else sa.inspect(op.get_bind())
    have = set() if offline else {c["name"] for c in insp.get_columns("apps")}
    for col in NEW_COLUMNS:
        if col.name not in have:
            op.add_column("apps", col)
    if offline or "app_releases" not in insp.get_table_names():
        op.create_table(
            "app_releases",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("app_id", sa.Integer(), nullable=False),
            sa.Column("release_name", sa.String(length=40), nullable=False),
            sa.Column("commit_sha", sa.String(length=40), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("status", sa.String(length=12), nullable=False),
            sa.ForeignKeyConstraint(["app_id"], ["apps.id"], name="fk_app_releases_app_id", ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id", name="pk_app_releases"),
        )
        op.create_index("ix_app_releases_app_id", "app_releases", ["app_id"])


def downgrade():
    # Nothing is dropped: MariaDB cannot roll DDL back and the data may matter.
    pass
