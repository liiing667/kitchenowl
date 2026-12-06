"""family timezone, ledger version, soft memberships, and ledger audit

Revision ID: f10a69101001
Revises: 9be931bd22d6
Create Date: 2026-12-07 00:30:00.000000

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "f10a69101001"
down_revision = "9be931bd22d6"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("household", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "timezone",
                sa.String(length=64),
                nullable=False,
                server_default="UTC",
            )
        )
        batch_op.add_column(
            sa.Column(
                "ledger_version",
                sa.Integer(),
                nullable=False,
                server_default="1",
            )
        )

    with op.batch_alter_table("household_member", schema=None) as batch_op:
        batch_op.add_column(sa.Column("removed_at", sa.DateTime(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "member_version",
                sa.Integer(),
                nullable=False,
                server_default="1",
            )
        )

    with op.batch_alter_table("expense", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("family_month", sa.String(length=7), nullable=True)
        )
        batch_op.add_column(sa.Column("ledger_version", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("migration_batch_id", sa.String(length=64), nullable=True)
        )
        batch_op.create_index("ix_expense_family_month", ["family_month"], unique=False)
        batch_op.create_index(
            "ix_expense_migration_batch_id", ["migration_batch_id"], unique=False
        )

    with op.batch_alter_table("expense_paid_for", schema=None) as batch_op:
        batch_op.add_column(sa.Column("member_version", sa.Integer(), nullable=True))

    op.create_table(
        "ledger_audit",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("household_id", sa.Integer(), nullable=False),
        sa.Column("audit_type", sa.String(length=64), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("member_user_id", sa.Integer(), nullable=True),
        sa.Column("ledger_version_from", sa.Integer(), nullable=True),
        sa.Column("ledger_version_to", sa.Integer(), nullable=True),
        sa.Column("summary", sa.String(length=255), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["household_id"], ["household.id"]),
        sa.ForeignKeyConstraint(["actor_user_id"], ["user.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ledger_audit_household_id", "ledger_audit", ["household_id"], unique=False
    )
    op.create_index(
        "ix_ledger_audit_audit_type", "ledger_audit", ["audit_type"], unique=False
    )
    op.create_index(
        "ix_ledger_audit_member_user_id",
        "ledger_audit",
        ["member_user_id"],
        unique=False,
    )


def downgrade():
    op.drop_index("ix_ledger_audit_member_user_id", table_name="ledger_audit")
    op.drop_index("ix_ledger_audit_audit_type", table_name="ledger_audit")
    op.drop_index("ix_ledger_audit_household_id", table_name="ledger_audit")
    op.drop_table("ledger_audit")

    with op.batch_alter_table("expense_paid_for", schema=None) as batch_op:
        batch_op.drop_column("member_version")

    with op.batch_alter_table("expense", schema=None) as batch_op:
        batch_op.drop_index("ix_expense_migration_batch_id")
        batch_op.drop_index("ix_expense_family_month")
        batch_op.drop_column("migration_batch_id")
        batch_op.drop_column("ledger_version")
        batch_op.drop_column("family_month")

    with op.batch_alter_table("household_member", schema=None) as batch_op:
        batch_op.drop_column("member_version")
        batch_op.drop_column("removed_at")

    with op.batch_alter_table("household", schema=None) as batch_op:
        batch_op.drop_column("ledger_version")
        batch_op.drop_column("timezone")
