"""suggestion scope: household/category/catalog version binding

Revision ID: uid69077_suggestion_scope
Revises: 9be931bd22d6
Create Date: 2026-12-07 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "uid69077_suggestion_scope"
down_revision = "9be931bd22d6"
branch_labels = None
depends_on = None


def upgrade():
    # Association rules become household/scoped instead of globally shared.
    with op.batch_alter_table("association") as batch_op:
        batch_op.add_column(
            sa.Column("household_id", sa.Integer(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("shoppinglist_id", sa.Integer(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("category_id", sa.Integer(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("suggestion_scope_epoch", sa.String(length=128), nullable=True)
        )
        batch_op.add_column(
            sa.Column("catalog_version", sa.String(length=64), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "status",
                sa.String(length=16),
                nullable=False,
                server_default="active",
            )
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_association_household_id_household"),
            "household",
            ["household_id"],
            ["id"],
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_association_shoppinglist_id_shoppinglist"),
            "shoppinglist",
            ["shoppinglist_id"],
            ["id"],
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_association_category_id_category"),
            "category",
            ["category_id"],
            ["id"],
        )
        batch_op.create_index(
            batch_op.f("ix_association_household_id"), ["household_id"]
        )
        batch_op.create_index(
            batch_op.f("ix_association_shoppinglist_id"), ["shoppinglist_id"]
        )
        batch_op.create_index(
            batch_op.f("ix_association_category_id"), ["category_id"]
        )
        batch_op.create_index(
            batch_op.f("ix_association_suggestion_scope_epoch"),
            ["suggestion_scope_epoch"],
        )

    # Legacy global rules cannot be attributed to a household and must never
    # be served as active suggestions; retain them as diagnostic cache only.
    op.execute(
        "UPDATE association SET status = 'diagnostic' WHERE household_id IS NULL"
    )

    # Explicit user-managed ordering overlay on items.
    with op.batch_alter_table("item") as batch_op:
        batch_op.add_column(
            sa.Column("manual_ordering", sa.Integer(), nullable=True)
        )

    # Auditing table for scoped suggestion runs.
    op.create_table(
        "suggestion_run",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("household_id", sa.Integer(), nullable=False),
        sa.Column("shoppinglist_id", sa.Integer(), nullable=True),
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column(
            "suggestion_scope_epoch", sa.String(length=128), nullable=False
        ),
        sa.Column("catalog_version", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default="active",
        ),
        sa.Column("instance_count", sa.Integer(), nullable=True),
        sa.Column("rule_count", sa.Integer(), nullable=True),
        sa.Column("diagnostics", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["household_id"],
            ["household.id"],
            name="fk_suggestion_run_household_id_household",
        ),
        sa.ForeignKeyConstraint(
            ["shoppinglist_id"],
            ["shoppinglist.id"],
            name="fk_suggestion_run_shoppinglist_id_shoppinglist",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["category.id"],
            name="fk_suggestion_run_category_id_category",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_suggestion_run"),
    )
    op.create_index(
        op.f("ix_suggestion_run_household_id"), "suggestion_run", ["household_id"]
    )
    op.create_index(
        op.f("ix_suggestion_run_shoppinglist_id"),
        "suggestion_run",
        ["shoppinglist_id"],
    )
    op.create_index(
        op.f("ix_suggestion_run_category_id"),
        "suggestion_run",
        ["category_id"],
    )
    op.create_index(
        op.f("ix_suggestion_run_suggestion_scope_epoch"),
        "suggestion_run",
        ["suggestion_scope_epoch"],
    )
    op.create_index(
        op.f("ix_suggestion_run_status"), "suggestion_run", ["status"]
    )


def downgrade():
    op.drop_index(op.f("ix_suggestion_run_status"), table_name="suggestion_run")
    op.drop_index(
        op.f("ix_suggestion_run_suggestion_scope_epoch"),
        table_name="suggestion_run",
    )
    op.drop_index(
        op.f("ix_suggestion_run_category_id"), table_name="suggestion_run"
    )
    op.drop_index(
        op.f("ix_suggestion_run_shoppinglist_id"),
        table_name="suggestion_run",
    )
    op.drop_index(
        op.f("ix_suggestion_run_household_id"),
        table_name="suggestion_run",
    )
    op.drop_table("suggestion_run")

    with op.batch_alter_table("item") as batch_op:
        batch_op.drop_column("manual_ordering")

    with op.batch_alter_table("association") as batch_op:
        batch_op.drop_index(batch_op.f("ix_association_suggestion_scope_epoch"))
        batch_op.drop_index(batch_op.f("ix_association_category_id"))
        batch_op.drop_index(batch_op.f("ix_association_shoppinglist_id"))
        batch_op.drop_index(batch_op.f("ix_association_household_id"))
        batch_op.drop_constraint(
            batch_op.f("fk_association_category_id_category"), type_="foreignkey"
        )
        batch_op.drop_constraint(
            batch_op.f("fk_association_shoppinglist_id_shoppinglist"),
            type_="foreignkey",
        )
        batch_op.drop_constraint(
            batch_op.f("fk_association_household_id_household"),
            type_="foreignkey",
        )
        batch_op.drop_column("status")
        batch_op.drop_column("catalog_version")
        batch_op.drop_column("suggestion_scope_epoch")
        batch_op.drop_column("category_id")
        batch_op.drop_column("shoppinglist_id")
        batch_op.drop_column("household_id")
