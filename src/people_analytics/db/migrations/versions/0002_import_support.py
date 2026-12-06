"""import support: open answers of retrospective events, flags on events

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-06 19:30:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0002'
down_revision: str | Sequence[str] | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('attrition_events', sa.Column('final_decision_factor', sa.Text(), nullable=True))
    op.add_column('attrition_events', sa.Column('situation_changed', sa.Text(), nullable=True))
    with op.batch_alter_table('consistency_flags', schema=None) as batch_op:
        batch_op.alter_column('submission_id', existing_type=sa.Integer(), nullable=True)
        batch_op.add_column(sa.Column('event_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            batch_op.f('fk_consistency_flags_event_id_attrition_events'),
            'attrition_events', ['event_id'], ['id'], ondelete='CASCADE')
        batch_op.create_check_constraint(
            batch_op.f('ck_consistency_flags_subject'),
            'submission_id IS NOT NULL OR event_id IS NOT NULL')


def downgrade() -> None:
    """Downgrade schema (flags that belong only to events cannot be represented in 0001)."""
    op.execute('DELETE FROM consistency_flags WHERE submission_id IS NULL')
    with op.batch_alter_table('consistency_flags', schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f('ck_consistency_flags_subject'), type_='check')
        batch_op.drop_constraint(
            batch_op.f('fk_consistency_flags_event_id_attrition_events'), type_='foreignkey')
        batch_op.drop_column('event_id')
        batch_op.alter_column('submission_id', existing_type=sa.Integer(), nullable=False)
    op.drop_column('attrition_events', 'situation_changed')
    op.drop_column('attrition_events', 'final_decision_factor')
