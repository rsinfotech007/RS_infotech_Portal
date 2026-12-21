"""companies a client deals with (sub_companies) + the companies.has_sub_companies switch.
Adds only. Every step checks first, so a re-run is harmless. MariaDB cannot roll DDL back: nothing is dropped.

Revision ID: 0006
Revises: 0005
"""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"


def upgrade():
    offline = op.get_context().as_sql  # `--sql` cannot inspect: emit everything
    insp = None if offline else sa.inspect(op.get_bind())
    if offline or "has_sub_companies" not in {c["name"] for c in insp.get_columns("companies")}:
        op.add_column("companies", sa.Column("has_sub_companies", sa.Boolean(), nullable=False, server_default=sa.text("0")))
    if offline or "sub_companies" not in insp.get_table_names():
        op.create_table(
            "sub_companies",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("company_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=80), nullable=False),
            sa.Column("name_key", sa.String(length=80), nullable=False),
            sa.Column("gst_number", sa.String(length=20), nullable=False, server_default=""),
            sa.Column("address_line1", sa.String(length=120), nullable=False),
            sa.Column("address_line2", sa.String(length=120), nullable=False, server_default=""),
            sa.Column("city", sa.String(length=60), nullable=False),
            sa.Column("state", sa.String(length=80), nullable=False),
            sa.Column("country", sa.String(length=80), nullable=False, server_default="India"),
            sa.Column("contact_person", sa.String(length=80), nullable=False),
            sa.Column("contact_phone", sa.String(length=20), nullable=False),
            sa.Column("email", sa.String(length=120), nullable=False),
            sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id", name="pk_sub_companies"),
            sa.ForeignKeyConstraint(["company_id"], ["companies.id"], name="fk_sub_companies_company_id", ondelete="RESTRICT"),
            sa.UniqueConstraint("company_id", "name_key", name="uq_sub_companies_company_name"),
        )
        op.create_index("ix_sub_companies_company_id", "sub_companies", ["company_id"])


def downgrade():
    pass  # nothing is dropped: the ids are permanent references for the apps
