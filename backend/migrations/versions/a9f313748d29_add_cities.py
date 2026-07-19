"""add_cities

Revision ID: 2026_06_27_add_cities
Revises: 2026_06_27_fix_fias
Create Date: 2026-06-27 18:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = '2026_06_27_add_cities'
down_revision = '2026_06_27_fix_fias'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS cities CASCADE")  # ← ДОБАВЬ ЭТУ СТРОКУ

    op.create_table(
        'cities',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('fias_id', sa.String(length=50), nullable=True),
        sa.Column('auchan_merchant_id', sa.String(length=50), nullable=True),
        sa.Column('priority', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('created_at', sa.DateTime(), nullable=False, server_default=sa.text('now()')),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name'),
    )


def downgrade() -> None:
    op.drop_table('cities')