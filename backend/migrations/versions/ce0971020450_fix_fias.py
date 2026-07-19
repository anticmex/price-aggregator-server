"""fix_fias

Revision ID: 2026_06_27_fix_fias
Revises: 2026_06_27_add_auchan_regions
Create Date: 2026-06-27 18:00:00.000000

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = '2026_06_27_fix_fias'
down_revision = '2026_06_27_add_auchan_regions'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Удаляем старую таблицу
    op.drop_table('auchan_regions')

    # Создаём новую с JSONB
    op.create_table(
        'auchan_regions',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('merchant_id', sa.String(length=50), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('fias_ids', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('fias_names', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('priority', sa.Integer(), nullable=False, server_default='4'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('created_at', sa.DateTime(), nullable=False, server_default=sa.text('now()')),
        sa.Column('updated_at', sa.DateTime(), nullable=False, server_default=sa.text('now()')),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('merchant_id'),
    )

    # GIN-индекс для поиска по массиву fias_ids
    op.create_index(
        'ix_auchan_region_fias_ids_gin',
        'auchan_regions',
        ['fias_ids'],
        postgresql_using='gin',
    )


def downgrade() -> None:
    op.drop_index('ix_auchan_region_fias_ids_gin', table_name='auchan_regions')
    op.drop_table('auchan_regions')