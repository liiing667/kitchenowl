"""add recipe scrape drafts and request identities

Revision ID: a7f3c9d2e1b4
Revises: 9be931bd22d6
Create Date: 2026-12-07 00:30:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "a7f3c9d2e1b4"
down_revision = "9be931bd22d6"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "recipe_scrape_draft",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("household_id", sa.Integer(), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("normalized_url", sa.String(length=2048), nullable=False),
        sa.Column("url_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("root_request_id", sa.String(length=64), nullable=True),
        sa.Column("last_request_id", sa.String(length=64), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("recipe_data", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("items_data", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("user_fields", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("edited_item_keys", sa.Text(), nullable=False, server_default="[]"),
        sa.Column(
            "confirm_steps",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("recipe_id", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["household_id"], ["household.id"]),
        sa.ForeignKeyConstraint(["recipe_id"], ["recipe.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "household_id",
            "url_fingerprint",
            name="uq_recipe_scrape_draft_household_url",
        ),
    )
    op.create_index(
        "ix_recipe_scrape_draft_household_id",
        "recipe_scrape_draft",
        ["household_id"],
    )
    op.create_index(
        "ix_recipe_scrape_draft_url_fingerprint",
        "recipe_scrape_draft",
        ["url_fingerprint"],
    )
    op.create_index(
        "ix_recipe_scrape_draft_root_request_id",
        "recipe_scrape_draft",
        ["root_request_id"],
    )
    op.create_index(
        "ix_recipe_scrape_draft_last_request_id",
        "recipe_scrape_draft",
        ["last_request_id"],
    )
    op.create_index(
        "ix_recipe_scrape_draft_recipe_id",
        "recipe_scrape_draft",
        ["recipe_id"],
    )

    op.create_table(
        "recipe_scrape_request",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("draft_id", sa.Integer(), nullable=True),
        sa.Column("household_id", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("parent_request_id", sa.String(length=64), nullable=True),
        sa.Column("attempt_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["draft_id"], ["recipe_scrape_draft.id"]),
        sa.ForeignKeyConstraint(["household_id"], ["household.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("request_id", name="uq_recipe_scrape_request_request_id"),
    )
    op.create_index(
        "ix_recipe_scrape_request_draft_id",
        "recipe_scrape_request",
        ["draft_id"],
    )
    op.create_index(
        "ix_recipe_scrape_request_household_id",
        "recipe_scrape_request",
        ["household_id"],
    )
    op.create_index(
        "ix_recipe_scrape_request_parent_request_id",
        "recipe_scrape_request",
        ["parent_request_id"],
    )


def downgrade():
    op.drop_index(
        "ix_recipe_scrape_request_parent_request_id",
        table_name="recipe_scrape_request",
    )
    op.drop_index(
        "ix_recipe_scrape_request_household_id",
        table_name="recipe_scrape_request",
    )
    op.drop_index(
        "ix_recipe_scrape_request_draft_id",
        table_name="recipe_scrape_request",
    )
    op.drop_table("recipe_scrape_request")

    op.drop_index("ix_recipe_scrape_draft_recipe_id", table_name="recipe_scrape_draft")
    op.drop_index(
        "ix_recipe_scrape_draft_last_request_id", table_name="recipe_scrape_draft"
    )
    op.drop_index(
        "ix_recipe_scrape_draft_root_request_id", table_name="recipe_scrape_draft"
    )
    op.drop_index(
        "ix_recipe_scrape_draft_url_fingerprint", table_name="recipe_scrape_draft"
    )
    op.drop_index(
        "ix_recipe_scrape_draft_household_id", table_name="recipe_scrape_draft"
    )
    op.drop_table("recipe_scrape_draft")
