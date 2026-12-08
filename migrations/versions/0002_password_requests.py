"""admin-handled password requests replace emailed reset tokens

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"


def upgrade():
    op.create_table(
        "password_requests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("done_at", sa.DateTime(), nullable=True),
        sa.Column("outcome", sa.String(length=10), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_password_requests_user_id", "password_requests", ["user_id"])
    op.create_index("ix_password_requests_created_at", "password_requests", ["created_at"])
    # The old token table is dropped only when it holds no rows: never throw data away.
    if op.get_context().as_sql:  # `--sql` rendering cannot look at rows: leave the old table alone
        return
    if op.get_bind().execute(sa.text("SELECT COUNT(*) FROM password_resets")).scalar() == 0:
        op.drop_table("password_resets")


def downgrade():
    op.drop_table("password_requests")
    if "password_resets" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "password_resets",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("used_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("token_hash"),
        )
