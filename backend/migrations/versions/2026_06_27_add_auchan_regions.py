"""add_auchan_regions

Revision ID: 2026_06_27_add_auchan_regions
Revises: 2026_06_27_add_api_sync_status
Create Date: 2026-06-27 01:00:00.000000

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = '2026_06_27_add_auchan_regions'
down_revision: Union[str, Sequence[str], None] = '2026_06_27_add_api_sync_status'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'auchan_regions',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('fias_id', sa.String(50), nullable=False),
        sa.Column('merchant_id', sa.String(50), nullable=False),
        sa.Column('city_name', sa.String(255), nullable=False),
        sa.Column('region_name', sa.String(255), nullable=False),
        sa.Column('priority', sa.Integer(), server_default='4', nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('fias_id', 'merchant_id', name='uq_auchan_region_fias_merchant'),
        sa.UniqueConstraint('fias_id', name='uq_auchan_region_fias_id'),
        sa.UniqueConstraint('merchant_id', name='uq_auchan_region_merchant_id'),
    )


def downgrade() -> None:
    op.drop_table('auchan_regions')