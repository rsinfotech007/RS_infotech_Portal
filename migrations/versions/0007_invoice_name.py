"""sub_companies.invoice_name: the legal name printed on bills. Adds only; safe to re-run.

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"


def upgrade():
    offline = op.get_context().as_sql  # `--sql` cannot inspect: emit everything
    have = set() if offline else {c["name"] for c in sa.inspect(op.get_bind()).get_columns("sub_companies")}
    if "invoice_name" not in have:
        op.add_column("sub_companies", sa.Column("invoice_name", sa.String(length=120), nullable=False, server_default=""))


def downgrade():
    pass  # nothing is dropped: MariaDB cannot roll DDL back and the data matters
