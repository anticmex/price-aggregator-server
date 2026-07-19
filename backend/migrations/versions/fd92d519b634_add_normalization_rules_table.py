"""add_normalization_rules_table

Revision ID: fd92d519b634
Revises: 23ca5fbc427a
Create Date: <оставь сгенерированную дату>
"""
import json
from alembic import op
import sqlalchemy as sa

revision = 'fd92d519b634'
down_revision = '23ca5fbc427a'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Таблица правил нормализации
    op.create_table(
        'normalization_rules',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('rule_type', sa.String(50), nullable=False),
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('value', sa.JSON(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint('rule_type', 'key', name='uq_normalization_rule_type_key'),
    )

    # Заполняем начальными стоп-словами
    stop_words = [
        "пастеризованное", "ультрапастеризованное", "свежее", "свежий",
        "тм", "торговая марка", "fresh", "pasteurized", "ультра",
        "питьевое", "йогуртный", "продукт", "напиток",
    ]
    for word in stop_words:
        op.execute(
            sa.text("INSERT INTO normalization_rules (rule_type, key) VALUES ('stop_word', :word)").bindparams(word=word)
        )

    # Начальные синонимы брендов
    brand_synonyms = {
        "Kinder Pingui": ["киндер пингви", "kinder pingui"],
        "Danone": ["данон", "danone"],
        "Простоквашино": ["простоквашино"],
        "Parmalat": ["parmalat", "пармалат"],
        "Чудо": ["чудо"],
        "Домик в деревне": ["домик в деревне"],
    }
    for canonical, variants in brand_synonyms.items():
        variants_json = json.dumps(variants, ensure_ascii=False)
        op.execute(
            sa.text(
                "INSERT INTO normalization_rules (rule_type, key, value) VALUES ('brand_synonym', :canonical, CAST(:variants AS json))"
            ).bindparams(canonical=canonical, variants=variants_json)
        )


def downgrade() -> None:
    op.drop_table('normalization_rules')