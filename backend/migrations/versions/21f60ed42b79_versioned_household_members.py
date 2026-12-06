"""versioned household members

Household members get their own surrogate id and a left_at timestamp so
removing a member keeps the expense history while revoking access. Expenses
and their paid_for entries now reference the household member (version)
instead of the user directly, so re-adding a user creates a fresh membership
without mixing up historical expenses.

Revision ID: 21f60ed42b79
Revises: 9be931bd22d6
Create Date: 2026-12-07 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '21f60ed42b79'
down_revision = '9be931bd22d6'
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()

    # 1. household_member: add surrogate id and left_at
    with op.batch_alter_table('household_member', schema=None) as batch_op:
        batch_op.add_column(sa.Column('id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('left_at', sa.DateTime(), nullable=True))

    # assign a unique id to every existing membership
    rows = connection.execute(
        sa.text('SELECT household_id, user_id FROM household_member')
    ).fetchall()
    for i, (household_id, user_id) in enumerate(rows, start=1):
        connection.execute(
            sa.text(
                'UPDATE household_member SET id = :id'
                ' WHERE household_id = :household_id AND user_id = :user_id'
            ),
            {"id": i, "household_id": household_id, "user_id": user_id},
        )

    with op.batch_alter_table('household_member', schema=None) as batch_op:
        batch_op.drop_constraint('pk_household_member', type_='primary')

    with op.batch_alter_table('household_member', schema=None) as batch_op:
        batch_op.alter_column('id', existing_type=sa.Integer(), nullable=False)
        batch_op.create_primary_key('pk_household_member', ['id'])
        batch_op.create_index(
            batch_op.f('ix_household_member_household_id'),
            ['household_id'],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f('ix_household_member_user_id'), ['user_id'], unique=False
        )

    if connection.dialect.name == 'postgresql':
        # make the id column auto increment on postgres
        op.execute('CREATE SEQUENCE household_member_id_seq')
        op.execute(
            'ALTER TABLE household_member ALTER COLUMN id'
            " SET DEFAULT nextval('household_member_id_seq')"
        )
        op.execute(
            "SELECT setval('household_member_id_seq',"
            ' COALESCE((SELECT MAX(id) FROM household_member), 0) + 1, false)'
        )

    # 2. expense.paid_by_id now references the household member id
    with op.batch_alter_table('expense', schema=None) as batch_op:
        batch_op.add_column(sa.Column('paid_by_member_id', sa.Integer(), nullable=True))

    op.execute(
        'UPDATE expense SET paid_by_member_id = ('
        ' SELECT hm.id FROM household_member hm'
        ' WHERE hm.household_id = expense.household_id'
        ' AND hm.user_id = expense.paid_by_id'
        ' )'
    )

    with op.batch_alter_table('expense', schema=None) as batch_op:
        batch_op.drop_constraint(
            'fk_expense_paid_by_id_user', type_='foreignkey'
        )
        batch_op.drop_column('paid_by_id')

    with op.batch_alter_table('expense', schema=None) as batch_op:
        batch_op.alter_column(
            'paid_by_member_id',
            new_column_name='paid_by_id',
            existing_type=sa.Integer(),
            nullable=True,
        )

    with op.batch_alter_table('expense', schema=None) as batch_op:
        batch_op.create_foreign_key(
            'fk_expense_paid_by_id_household_member',
            'household_member',
            ['paid_by_id'],
            ['id'],
        )

    # 3. expense_paid_for.user_id now references the household member id
    with op.batch_alter_table('expense_paid_for', schema=None) as batch_op:
        batch_op.add_column(sa.Column('member_id', sa.Integer(), nullable=True))

    op.execute(
        'UPDATE expense_paid_for SET member_id = ('
        ' SELECT hm.id FROM household_member hm'
        ' JOIN expense e ON e.id = expense_paid_for.expense_id'
        ' WHERE hm.household_id = e.household_id'
        ' AND hm.user_id = expense_paid_for.user_id'
        ' )'
    )
    # drop entries that cannot be attributed to a household member
    op.execute('DELETE FROM expense_paid_for WHERE member_id IS NULL')

    with op.batch_alter_table('expense_paid_for', schema=None) as batch_op:
        batch_op.drop_constraint('pk_expense_paid_for', type_='primary')
        batch_op.drop_constraint(
            'fk_expense_paid_for_user_id_user', type_='foreignkey'
        )
        batch_op.drop_column('user_id')

    with op.batch_alter_table('expense_paid_for', schema=None) as batch_op:
        batch_op.alter_column('member_id', existing_type=sa.Integer(), nullable=False)
        batch_op.create_primary_key(
            'pk_expense_paid_for', ['expense_id', 'member_id']
        )
        batch_op.create_foreign_key(
            'fk_expense_paid_for_member_id_household_member',
            'household_member',
            ['member_id'],
            ['id'],
        )


def downgrade():
    # 1. expense_paid_for back to user references
    with op.batch_alter_table('expense_paid_for', schema=None) as batch_op:
        batch_op.add_column(sa.Column('user_id', sa.Integer(), nullable=True))

    op.execute(
        'UPDATE expense_paid_for SET user_id = ('
        ' SELECT hm.user_id FROM household_member hm'
        ' WHERE hm.id = expense_paid_for.member_id'
        ' )'
    )
    op.execute('DELETE FROM expense_paid_for WHERE user_id IS NULL')

    with op.batch_alter_table('expense_paid_for', schema=None) as batch_op:
        batch_op.drop_constraint('pk_expense_paid_for', type_='primary')

    with op.batch_alter_table('expense_paid_for', schema=None) as batch_op:
        batch_op.drop_constraint(
            'fk_expense_paid_for_member_id_household_member', type_='foreignkey'
        )
        batch_op.drop_column('member_id')

    with op.batch_alter_table('expense_paid_for', schema=None) as batch_op:
        batch_op.alter_column('user_id', existing_type=sa.Integer(), nullable=False)
        batch_op.create_primary_key('pk_expense_paid_for', ['expense_id', 'user_id'])
        batch_op.create_foreign_key(
            'fk_expense_paid_for_user_id_user', 'user', ['user_id'], ['id']
        )

    # 2. expense.paid_by_id back to user references
    with op.batch_alter_table('expense', schema=None) as batch_op:
        batch_op.add_column(sa.Column('paid_by_user_id', sa.Integer(), nullable=True))

    op.execute(
        'UPDATE expense SET paid_by_user_id = ('
        ' SELECT hm.user_id FROM household_member hm'
        ' WHERE hm.id = expense.paid_by_id'
        ' )'
    )

    with op.batch_alter_table('expense', schema=None) as batch_op:
        batch_op.drop_constraint(
            'fk_expense_paid_by_id_household_member', type_='foreignkey'
        )
        batch_op.drop_column('paid_by_id')

    with op.batch_alter_table('expense', schema=None) as batch_op:
        batch_op.alter_column(
            'paid_by_user_id',
            new_column_name='paid_by_id',
            existing_type=sa.Integer(),
            nullable=True,
        )

    with op.batch_alter_table('expense', schema=None) as batch_op:
        batch_op.create_foreign_key(
            'fk_expense_paid_by_id_user', 'user', ['paid_by_id'], ['id']
        )

    # 3. household_member back to the composite primary key
    op.execute('DELETE FROM household_member WHERE left_at IS NOT NULL')

    with op.batch_alter_table('household_member', schema=None) as batch_op:
        batch_op.drop_constraint('pk_household_member', type_='primary')

    with op.batch_alter_table('household_member', schema=None) as batch_op:
        batch_op.create_primary_key(
            'pk_household_member', ['household_id', 'user_id']
        )
        batch_op.drop_index(batch_op.f('ix_household_member_user_id'))
        batch_op.drop_index(batch_op.f('ix_household_member_household_id'))
        batch_op.drop_column('left_at')
        batch_op.drop_column('id')

    if op.get_bind().dialect.name == 'postgresql':
        op.execute('DROP SEQUENCE household_member_id_seq')
