"""stage 7: text analyses, HR initiatives

Nothing wrote to ``text_classifications`` and ``hr_initiatives`` before this revision, so both
tables are created anew.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-07 18:00:00

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0003'
down_revision: str | Sequence[str] | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _status() -> sa.Enum:
    return sa.Enum('planned', 'in_progress', 'completed', 'cancelled', name='initiative_status',
                   native_enum=False, create_constraint=True, length=32)


def _foreign_key(table: str, column: str, target: str, ondelete: str | None):
    return sa.ForeignKeyConstraint([column], [f'{target}.id'],
                                   name=op.f(f'fk_{table}_{column}_{target}'), ondelete=ondelete)


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_table('text_classifications')
    op.drop_table('hr_initiatives')
    op.create_table(
        'text_analyses',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('response_id', sa.Integer(), nullable=False),
        sa.Column('algorithm_version', sa.String(length=64), nullable=False),
        sa.Column('language', sa.String(length=8), nullable=False),
        sa.Column('sentiment', sa.String(length=16), nullable=True),
        sa.Column('key_phrases', sa.JSON(), nullable=False),
        sa.Column('needs_review', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        _foreign_key('text_analyses', 'response_id', 'survey_responses', 'CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_text_analyses')),
        sa.UniqueConstraint('response_id', 'algorithm_version',
                            name=op.f('uq_text_analyses_response_id_algorithm_version')))
    op.create_table(
        'text_classifications',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('analysis_id', sa.Integer(), nullable=False),
        sa.Column('factor', sa.String(length=64), nullable=False),
        sa.Column('confidence', sa.Float(), nullable=False),
        sa.Column('is_primary', sa.Boolean(), nullable=False),
        sa.Column('needs_review', sa.Boolean(), nullable=False),
        sa.CheckConstraint('confidence >= 0 AND confidence <= 1',
                           name=op.f('ck_text_classifications_confidence_range')),
        _foreign_key('text_classifications', 'analysis_id', 'text_analyses', 'CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_text_classifications')),
        sa.UniqueConstraint('analysis_id', 'factor',
                            name=op.f('uq_text_classifications_analysis_id_factor')))
    op.create_table(
        'hr_initiatives',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('team_id', sa.Integer(), nullable=True),
        sa.Column('owner_user_id', sa.Integer(), nullable=True),
        sa.Column('start_date', sa.Date(), nullable=True),
        sa.Column('planned_end_date', sa.Date(), nullable=True),
        sa.Column('end_date', sa.Date(), nullable=True),
        sa.Column('status', _status(), nullable=False),
        sa.Column('metrics', sa.JSON(), nullable=False),
        sa.Column('result_comment', sa.Text(), nullable=True),
        sa.Column('is_demo', sa.Boolean(), nullable=False),
        sa.Column('baseline_survey_id', sa.Integer(), nullable=True),
        sa.Column('follow_up_survey_id', sa.Integer(), nullable=True),
        sa.Column('recommendation_id', sa.Integer(), nullable=True),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            'end_date IS NULL OR start_date IS NULL OR end_date >= start_date',
            name=op.f('ck_hr_initiatives_dates_order')),
        sa.CheckConstraint(
            'planned_end_date IS NULL OR start_date IS NULL OR planned_end_date >= start_date',
            name=op.f('ck_hr_initiatives_planned_dates_order')),
        sa.CheckConstraint("status != 'completed' OR end_date IS NOT NULL",
                           name=op.f('ck_hr_initiatives_completed_date')),
        _foreign_key('hr_initiatives', 'team_id', 'teams', None),
        _foreign_key('hr_initiatives', 'owner_user_id', 'users', 'SET NULL'),
        _foreign_key('hr_initiatives', 'created_by', 'users', 'SET NULL'),
        _foreign_key('hr_initiatives', 'baseline_survey_id', 'surveys', 'SET NULL'),
        _foreign_key('hr_initiatives', 'follow_up_survey_id', 'surveys', 'SET NULL'),
        _foreign_key('hr_initiatives', 'recommendation_id', 'recommendations', 'SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_hr_initiatives')))


def downgrade() -> None:
    """Downgrade schema. Analyses and initiatives are lost: 0002 cannot represent them."""
    op.drop_table('hr_initiatives')
    op.drop_table('text_classifications')
    op.drop_table('text_analyses')
    op.create_table(
        'hr_initiatives',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('team_id', sa.Integer(), nullable=True),
        sa.Column('owner_user_id', sa.Integer(), nullable=True),
        sa.Column('start_date', sa.Date(), nullable=True),
        sa.Column('end_date', sa.Date(), nullable=True),
        sa.Column('status', _status(), nullable=False),
        sa.Column('related_metric', sa.String(length=64), nullable=True),
        sa.Column('baseline_value', sa.Float(), nullable=True),
        sa.Column('follow_up_value', sa.Float(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            'end_date IS NULL OR start_date IS NULL OR end_date >= start_date',
            name=op.f('ck_hr_initiatives_dates_order')),
        _foreign_key('hr_initiatives', 'owner_user_id', 'users', 'SET NULL'),
        _foreign_key('hr_initiatives', 'team_id', 'teams', 'SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_hr_initiatives')))
    op.create_table(
        'text_classifications',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('response_id', sa.Integer(), nullable=False),
        sa.Column('factor', sa.String(length=64), nullable=False),
        sa.Column('confidence', sa.Float(), nullable=False),
        sa.Column('sentiment', sa.String(length=16), nullable=True),
        sa.Column('algorithm_version', sa.String(length=64), nullable=False),
        sa.Column('needs_review', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('confidence >= 0 AND confidence <= 1',
                           name=op.f('ck_text_classifications_confidence_range')),
        _foreign_key('text_classifications', 'response_id', 'survey_responses', 'CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_text_classifications')))
    op.create_index(op.f('ix_text_classifications_response_id'), 'text_classifications',
                    ['response_id'])
