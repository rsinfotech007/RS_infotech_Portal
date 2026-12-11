"""company details for the client list (GST number, address, country, state, city). Adds only; safe to re-run.

Revision ID: 0004
Revises: 0003
"""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"

COLUMNS = [("gst_number", 15), ("address1", 150), ("address2", 150), ("city", 80), ("state", 60), ("country", 60)]


def upgrade():
    offline = op.get_context().as_sql  # `--sql` cannot inspect: emit everything
    have = set() if offline else {c["name"] for c in sa.inspect(op.get_bind()).get_columns("companies")}
    for name, size in COLUMNS:
        if name not in have:
            op.add_column("companies", sa.Column(name, sa.String(length=size), nullable=False, server_default=""))


def downgrade():
    pass  # nothing is dropped: MariaDB cannot roll DDL back and the data matters
