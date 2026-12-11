"""per-user app access. Existing client users keep what they had today: every app their company has.
Adds only. The backfill runs only when the table is created, so a re-run cannot duplicate rows.

Revision ID: 0005
Revises: 0004
"""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"


def upgrade():
    offline = op.get_context().as_sql  # `--sql` cannot inspect: emit everything
    if not offline and "user_apps" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "user_apps",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("app_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_user_apps_user_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["app_id"], ["apps.id"], name="fk_user_apps_app_id", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "app_id", name="pk_user_apps"),
    )
    users = sa.table("users", sa.column("id"), sa.column("role"), sa.column("company_id"))
    company_apps = sa.table("company_apps", sa.column("company_id"), sa.column("app_id"))
    user_apps = sa.table("user_apps", sa.column("user_id"), sa.column("app_id"))
    op.execute(user_apps.insert().from_select(
        ["user_id", "app_id"],
        sa.select(users.c.id, company_apps.c.app_id).select_from(users.join(company_apps, company_apps.c.company_id == users.c.company_id))
        .where(users.c.role == "user")))


def downgrade():
    pass  # nothing is dropped: MariaDB cannot roll DDL back and the data matters
