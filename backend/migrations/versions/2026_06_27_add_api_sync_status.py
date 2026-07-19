"""add_api_sync_status

Revision ID: 2026_06_27_add_api_sync_status
Revises: fd92d519b634
Create Date: 2026-06-27 00:00:00.000000

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = '2026_06_27_add_api_sync_status'
down_revision: Union[str, Sequence[str], None] = 'fd92d519b634'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'api_sync_status',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('retailer_id', sa.Integer(), nullable=False),
        sa.Column('api_healthy', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('last_health_check_at', sa.DateTime(), nullable=True),
        sa.Column('last_success_at', sa.DateTime(), nullable=True),
        sa.Column('next_run_at', sa.DateTime(), nullable=True),
        sa.Column('consecutive_failures', sa.Integer(), server_default='0', nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=True),
        sa.ForeignKeyConstraint(['retailer_id'], ['retail_chains.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('retailer_id', name='uq_api_sync_status_retailer_id')
    )


def downgrade() -> None:
    op.drop_table('api_sync_status')