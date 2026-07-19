"""add_normalized_fields_to_retailer_products

Revision ID: 23ca5fbc427a
Revises: <предыдущая ревизия>
Create Date: <сгенерированная дата>
"""
from alembic import op
import sqlalchemy as sa

revision = '23ca5fbc427a'
down_revision = '67a0098378bb'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('retailer_products', sa.Column('normalized_name', sa.Text(), nullable=True))
    op.add_column('retailer_products', sa.Column('normalized_brand', sa.Text(), nullable=True))
    op.add_column('retailer_products', sa.Column('normalized_quantity_value', sa.Float(), nullable=True))
    op.add_column('retailer_products', sa.Column('normalized_quantity_unit', sa.String(10), nullable=True))
    op.add_column('retailer_products', sa.Column('product_key', sa.Text(), nullable=True))
    op.create_index('ix_retailer_products_product_key', 'retailer_products', ['product_key'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_retailer_products_product_key', table_name='retailer_products')
    op.drop_column('retailer_products', 'product_key')
    op.drop_column('retailer_products', 'normalized_quantity_unit')
    op.drop_column('retailer_products', 'normalized_quantity_value')
    op.drop_column('retailer_products', 'normalized_brand')
    op.drop_column('retailer_products', 'normalized_name')