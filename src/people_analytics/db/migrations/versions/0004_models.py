"""stage 8: completeness of terminations, model files, numeric predictions

Plain ``ADD COLUMN`` for ``surveys`` and ``model_versions``: rebuilding a parent table would
cascade to the answers.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-08 23:30:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0004'
down_revision: str | Sequence[str] | None = '0003'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('surveys', sa.Column('terminations_known_until', sa.Date(), nullable=True))
    op.add_column('model_versions',
                  sa.Column('artifact_sha256', sa.String(length=64), nullable=True))
    with op.batch_alter_table('predictions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('predicted_value', sa.Float(), nullable=True))
        batch_op.create_check_constraint(
            batch_op.f('ck_predictions_value_range'),
            'predicted_value IS NULL OR (predicted_value >= 0 AND predicted_value <= 100)')


def downgrade() -> None:
    """Downgrade schema. Predictions without a probability lose their value."""
    with op.batch_alter_table('predictions', schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f('ck_predictions_value_range'), type_='check')
        batch_op.drop_column('predicted_value')
    op.drop_column('model_versions', 'artifact_sha256')
    op.drop_column('surveys', 'terminations_known_until')
