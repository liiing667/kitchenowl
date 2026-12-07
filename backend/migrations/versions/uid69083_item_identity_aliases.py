"""item identity aliases

Revision ID: uid69083itemalias
Revises: 9be931bd22d6
Create Date: 2026-12-07 05:20:00.000000

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "uid69083itemalias"
down_revision = "9be931bd22d6"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "item_alias",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "household_id",
            sa.Integer(),
            sa.ForeignKey("household.id", name="fk_item_alias_household_id_household"),
            nullable=False,
        ),
        sa.Column("target_item_id", sa.Integer(), nullable=False),
        sa.Column("source_item_id", sa.Integer(), nullable=False),
        sa.Column("source_name", sa.String(length=128), nullable=False),
        sa.Column("target_name", sa.String(length=128), nullable=False),
        sa.Column("normalized_source_name", sa.String(length=128), nullable=False),
        sa.Column("merge_batch_id", sa.String(length=128), nullable=True),
        sa.Column(
            "reason",
            sa.String(length=64),
            nullable=False,
            server_default="manual_merge",
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "household_id",
            "source_item_id",
            "target_item_id",
            name="uq_item_alias_household_source_target",
        ),
    )
    op.create_index(
        "ix_item_alias_household_id", "item_alias", ["household_id"], unique=False
    )
    op.create_index(
        "ix_item_alias_target_item_id", "item_alias", ["target_item_id"], unique=False
    )
    op.create_index(
        "ix_item_alias_source_item_id", "item_alias", ["source_item_id"], unique=False
    )
    op.create_index(
        "ix_item_alias_normalized_source_name",
        "item_alias",
        ["normalized_source_name"],
        unique=False,
    )
    op.create_index(
        "ix_item_alias_merge_batch_id", "item_alias", ["merge_batch_id"], unique=False
    )


def downgrade():
    op.drop_index("ix_item_alias_merge_batch_id", table_name="item_alias")
    op.drop_index("ix_item_alias_normalized_source_name", table_name="item_alias")
    op.drop_index("ix_item_alias_source_item_id", table_name="item_alias")
    op.drop_index("ix_item_alias_target_item_id", table_name="item_alias")
    op.drop_index("ix_item_alias_household_id", table_name="item_alias")
    op.drop_table("item_alias")
