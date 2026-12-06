"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-12-06 13:11:45.978200

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0001'
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('methodology_versions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('version', sa.String(length=32), nullable=False),
    sa.Column('title', sa.String(length=255), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('yaml_snapshot', sa.Text(), nullable=False),
    sa.Column('item_set_hash', sa.String(length=64), nullable=False),
    sa.Column('index_hashes', sa.JSON(), nullable=False),
    sa.Column('loaded_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_methodology_versions')),
    sa.UniqueConstraint('version', name=op.f('uq_methodology_versions_version'))
    )
    op.create_table('users',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('username', sa.String(length=64), nullable=False),
    sa.Column('password_hash', sa.String(length=128), nullable=False),
    sa.Column('role', sa.Enum('hr', 'manager', 'admin', name='role', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('extra_permissions', sa.JSON(), nullable=False),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('last_login_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users')),
    sa.UniqueConstraint('username', name=op.f('uq_users_username'))
    )
    op.create_table('audit_log',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('occurred_at', sa.DateTime(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.Column('username', sa.String(length=64), nullable=True),
    sa.Column('action', sa.String(length=64), nullable=False),
    sa.Column('success', sa.Boolean(), nullable=False),
    sa.Column('target_type', sa.String(length=64), nullable=True),
    sa.Column('target_id', sa.String(length=64), nullable=True),
    sa.Column('details', sa.JSON(), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_audit_log_user_id_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_audit_log'))
    )
    with op.batch_alter_table('audit_log', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_audit_log_action'), ['action'], unique=False)
        batch_op.create_index(batch_op.f('ix_audit_log_occurred_at'), ['occurred_at'], unique=False)

    op.create_table('import_logs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('file_name', sa.String(length=255), nullable=False),
    sa.Column('stored_path', sa.String(length=512), nullable=True),
    sa.Column('file_sha256', sa.String(length=64), nullable=True),
    sa.Column('dataset_type', sa.Enum('DEMO', 'REAL', name='dataset_type', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('imported_by', sa.Integer(), nullable=True),
    sa.Column('imported_at', sa.DateTime(), nullable=False),
    sa.Column('total_rows', sa.Integer(), nullable=False),
    sa.Column('successful_rows', sa.Integer(), nullable=False),
    sa.Column('failed_rows', sa.Integer(), nullable=False),
    sa.Column('status', sa.Enum('pending', 'committed', 'partial', 'failed', 'cancelled', name='import_status', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('duplicate_policy', sa.String(length=16), nullable=True),
    sa.Column('details', sa.JSON(), nullable=False),
    sa.CheckConstraint('total_rows >= 0 AND successful_rows >= 0 AND failed_rows >= 0', name=op.f('ck_import_logs_row_counts')),
    sa.ForeignKeyConstraint(['imported_by'], ['users.id'], name=op.f('fk_import_logs_imported_by_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_import_logs'))
    )
    with op.batch_alter_table('import_logs', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_import_logs_file_sha256'), ['file_sha256'], unique=False)

    op.create_table('model_versions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('model_type', sa.String(length=32), nullable=False),
    sa.Column('algorithm', sa.String(length=64), nullable=False),
    sa.Column('status', sa.Enum('draft', 'demo', 'active', 'rejected', name='model_status', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('training_date', sa.DateTime(), nullable=False),
    sa.Column('training_dataset_version', sa.String(length=64), nullable=True),
    sa.Column('dataset_hash', sa.String(length=64), nullable=True),
    sa.Column('metrics', sa.JSON(), nullable=False),
    sa.Column('parameters', sa.JSON(), nullable=False),
    sa.Column('artifact_path', sa.String(length=512), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_model_versions_created_by_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_model_versions')),
    sa.UniqueConstraint('name', name=op.f('uq_model_versions_name'))
    )
    op.create_table('questions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('methodology_version_id', sa.Integer(), nullable=False),
    sa.Column('code', sa.String(length=32), nullable=False),
    sa.Column('block', sa.String(length=16), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('scale_id', sa.String(length=64), nullable=False),
    sa.Column('scale_type', sa.String(length=32), nullable=False),
    sa.Column('reverse', sa.Boolean(), nullable=False),
    sa.Column('domains', sa.JSON(), nullable=False),
    sa.ForeignKeyConstraint(['methodology_version_id'], ['methodology_versions.id'], name=op.f('fk_questions_methodology_version_id_methodology_versions'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_questions')),
    sa.UniqueConstraint('methodology_version_id', 'code', name=op.f('uq_questions_methodology_version_id_code'))
    )
    op.create_table('surveys',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('code', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=255), nullable=False),
    sa.Column('period', sa.String(length=64), nullable=True),
    sa.Column('survey_date', sa.Date(), nullable=False),
    sa.Column('methodology_version_id', sa.Integer(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['methodology_version_id'], ['methodology_versions.id'], name=op.f('fk_surveys_methodology_version_id_methodology_versions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_surveys')),
    sa.UniqueConstraint('code', name=op.f('uq_surveys_code'))
    )
    op.create_table('teams',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('department', sa.String(length=128), nullable=True),
    sa.Column('manager_user_id', sa.Integer(), nullable=True),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['manager_user_id'], ['users.id'], name=op.f('fk_teams_manager_user_id_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_teams')),
    sa.UniqueConstraint('name', name=op.f('uq_teams_name'))
    )
    op.create_table('employees',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('pseudonymous_id', sa.String(length=64), nullable=False),
    sa.Column('team_id', sa.Integer(), nullable=True),
    sa.Column('position', sa.String(length=128), nullable=True),
    sa.Column('job_level', sa.String(length=32), nullable=True),
    sa.Column('tenure_years', sa.Float(), nullable=True),
    sa.Column('hire_date', sa.Date(), nullable=True),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint('tenure_years IS NULL OR (tenure_years >= 0 AND tenure_years <= 60)', name=op.f('ck_employees_tenure_range')),
    sa.ForeignKeyConstraint(['team_id'], ['teams.id'], name=op.f('fk_employees_team_id_teams'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_employees')),
    sa.UniqueConstraint('pseudonymous_id', name=op.f('uq_employees_pseudonymous_id'))
    )
    op.create_table('hr_initiatives',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('title', sa.String(length=255), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('team_id', sa.Integer(), nullable=True),
    sa.Column('owner_user_id', sa.Integer(), nullable=True),
    sa.Column('start_date', sa.Date(), nullable=True),
    sa.Column('end_date', sa.Date(), nullable=True),
    sa.Column('status', sa.Enum('planned', 'in_progress', 'completed', 'cancelled', name='initiative_status', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('related_metric', sa.String(length=64), nullable=True),
    sa.Column('baseline_value', sa.Float(), nullable=True),
    sa.Column('follow_up_value', sa.Float(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint('end_date IS NULL OR start_date IS NULL OR end_date >= start_date', name=op.f('ck_hr_initiatives_dates_order')),
    sa.ForeignKeyConstraint(['owner_user_id'], ['users.id'], name=op.f('fk_hr_initiatives_owner_user_id_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['team_id'], ['teams.id'], name=op.f('fk_hr_initiatives_team_id_teams'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_hr_initiatives'))
    )
    op.create_table('user_teams',
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('team_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['team_id'], ['teams.id'], name=op.f('fk_user_teams_team_id_teams'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_user_teams_user_id_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', 'team_id', name=op.f('pk_user_teams'))
    )
    op.create_table('attrition_events',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('employee_id', sa.Integer(), nullable=False),
    sa.Column('source_type', sa.Enum('retrospective', 'survey', 'hris', name='event_source', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('event_type', sa.String(length=32), nullable=True),
    sa.Column('event_date', sa.Date(), nullable=True),
    sa.Column('event_date_precision', sa.Enum('exact', 'month', 'quarter', 'approx', name='date_precision', native_enum=False, create_constraint=True, length=32), nullable=True),
    sa.Column('response_date', sa.Date(), nullable=True),
    sa.Column('intention_level', sa.Integer(), nullable=True),
    sa.Column('decided_to_leave', sa.String(length=16), nullable=True),
    sa.Column('primary_factor', sa.String(length=64), nullable=True),
    sa.Column('additional_factors', sa.JSON(), nullable=False),
    sa.Column('outcome', sa.Enum('stayed', 'left', 'unknown', name='event_outcome', native_enum=False, create_constraint=True, length=32), nullable=True),
    sa.Column('actual_termination_date', sa.Date(), nullable=True),
    sa.Column('termination_type', sa.Enum('voluntary', 'involuntary', 'other', name='termination_type', native_enum=False, create_constraint=True, length=32), nullable=True),
    sa.Column('survey_id', sa.Integer(), nullable=True),
    sa.Column('import_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint('intention_level IS NULL OR (intention_level BETWEEN 1 AND 5)', name=op.f('ck_attrition_events_intention_range')),
    sa.ForeignKeyConstraint(['employee_id'], ['employees.id'], name=op.f('fk_attrition_events_employee_id_employees'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['import_id'], ['import_logs.id'], name=op.f('fk_attrition_events_import_id_import_logs'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['survey_id'], ['surveys.id'], name=op.f('fk_attrition_events_survey_id_surveys'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_attrition_events'))
    )
    with op.batch_alter_table('attrition_events', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_attrition_events_employee_id'), ['employee_id'], unique=False)

    op.create_table('predictions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('employee_id', sa.Integer(), nullable=True),
    sa.Column('team_id', sa.Integer(), nullable=True),
    sa.Column('survey_id', sa.Integer(), nullable=True),
    sa.Column('prediction_type', sa.String(length=32), nullable=False),
    sa.Column('probability', sa.Float(), nullable=True),
    sa.Column('risk_level', sa.String(length=16), nullable=True),
    sa.Column('horizon_months', sa.Integer(), nullable=True),
    sa.Column('model_version_id', sa.Integer(), nullable=False),
    sa.Column('feature_snapshot_date', sa.Date(), nullable=True),
    sa.Column('reliability_status', sa.String(length=32), nullable=True),
    sa.Column('explanation', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint('employee_id IS NOT NULL OR team_id IS NOT NULL', name=op.f('ck_predictions_subject')),
    sa.CheckConstraint('probability IS NULL OR (probability >= 0 AND probability <= 1)', name=op.f('ck_predictions_probability_range')),
    sa.ForeignKeyConstraint(['employee_id'], ['employees.id'], name=op.f('fk_predictions_employee_id_employees'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['model_version_id'], ['model_versions.id'], name=op.f('fk_predictions_model_version_id_model_versions')),
    sa.ForeignKeyConstraint(['survey_id'], ['surveys.id'], name=op.f('fk_predictions_survey_id_surveys'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['team_id'], ['teams.id'], name=op.f('fk_predictions_team_id_teams'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_predictions'))
    )
    with op.batch_alter_table('predictions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_predictions_employee_id'), ['employee_id'], unique=False)

    op.create_table('recommendations',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('scope', sa.Enum('individual', 'team', 'organization', name='recommendation_scope', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('employee_id', sa.Integer(), nullable=True),
    sa.Column('team_id', sa.Integer(), nullable=True),
    sa.Column('survey_id', sa.Integer(), nullable=True),
    sa.Column('factor', sa.String(length=64), nullable=True),
    sa.Column('problem', sa.Text(), nullable=False),
    sa.Column('data_basis', sa.Text(), nullable=False),
    sa.Column('action', sa.Text(), nullable=False),
    sa.Column('expected_result', sa.Text(), nullable=True),
    sa.Column('responsible_role', sa.String(length=64), nullable=True),
    sa.Column('timeframe', sa.String(length=64), nullable=True),
    sa.Column('verification', sa.Text(), nullable=True),
    sa.Column('priority', sa.Float(), nullable=True),
    sa.Column('source', sa.Enum('rule', 'template', 'llm', name='recommendation_source', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('generator_version', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['employee_id'], ['employees.id'], name=op.f('fk_recommendations_employee_id_employees'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['survey_id'], ['surveys.id'], name=op.f('fk_recommendations_survey_id_surveys'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['team_id'], ['teams.id'], name=op.f('fk_recommendations_team_id_teams'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_recommendations'))
    )
    op.create_table('submissions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('employee_id', sa.Integer(), nullable=False),
    sa.Column('survey_id', sa.Integer(), nullable=False),
    sa.Column('team_id_snapshot', sa.Integer(), nullable=False),
    sa.Column('position_snapshot', sa.String(length=128), nullable=True),
    sa.Column('job_level_snapshot', sa.String(length=32), nullable=True),
    sa.Column('tenure_years_snapshot', sa.Float(), nullable=True),
    sa.Column('context', sa.JSON(), nullable=False),
    sa.Column('submitted_at', sa.Date(), nullable=False),
    sa.Column('import_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint('tenure_years_snapshot IS NULL OR (tenure_years_snapshot >= 0 AND tenure_years_snapshot <= 60)', name=op.f('ck_submissions_tenure_snapshot_range')),
    sa.ForeignKeyConstraint(['employee_id'], ['employees.id'], name=op.f('fk_submissions_employee_id_employees'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['import_id'], ['import_logs.id'], name=op.f('fk_submissions_import_id_import_logs'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['survey_id'], ['surveys.id'], name=op.f('fk_submissions_survey_id_surveys'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['team_id_snapshot'], ['teams.id'], name=op.f('fk_submissions_team_id_snapshot_teams')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_submissions')),
    sa.UniqueConstraint('employee_id', 'survey_id', name=op.f('uq_submissions_employee_id_survey_id'))
    )
    with op.batch_alter_table('submissions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_submissions_team_id_snapshot'), ['team_id_snapshot'], unique=False)

    op.create_table('consistency_flags',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('submission_id', sa.Integer(), nullable=False),
    sa.Column('rule_code', sa.String(length=64), nullable=False),
    sa.Column('severity', sa.Enum('info', 'warning', name='flag_severity', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('message', sa.Text(), nullable=False),
    sa.Column('question_codes', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['submission_id'], ['submissions.id'], name=op.f('fk_consistency_flags_submission_id_submissions'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_consistency_flags'))
    )
    op.create_table('employee_metrics',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('submission_id', sa.Integer(), nullable=False),
    sa.Column('employee_id', sa.Integer(), nullable=False),
    sa.Column('survey_id', sa.Integer(), nullable=False),
    sa.Column('metric_name', sa.String(length=64), nullable=False),
    sa.Column('value', sa.Float(), nullable=True),
    sa.Column('status', sa.Enum('ok', 'insufficient', 'unreliable', name='metric_status', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('n_valid', sa.Integer(), nullable=False),
    sa.Column('n_total', sa.Integer(), nullable=False),
    sa.Column('calculation_version', sa.String(length=32), nullable=False),
    sa.Column('item_set_hash', sa.String(length=64), nullable=True),
    sa.Column('calculated_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint("(status = 'insufficient' AND value IS NULL) OR (status != 'insufficient' AND value IS NOT NULL)", name=op.f('ck_employee_metrics_value_status')),
    sa.CheckConstraint('n_valid >= 0 AND n_total >= n_valid', name=op.f('ck_employee_metrics_counts')),
    sa.CheckConstraint('value IS NULL OR (value >= 0 AND value <= 100)', name=op.f('ck_employee_metrics_value_range')),
    sa.ForeignKeyConstraint(['employee_id'], ['employees.id'], name=op.f('fk_employee_metrics_employee_id_employees'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['submission_id'], ['submissions.id'], name=op.f('fk_employee_metrics_submission_id_submissions'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['survey_id'], ['surveys.id'], name=op.f('fk_employee_metrics_survey_id_surveys'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_employee_metrics')),
    sa.UniqueConstraint('submission_id', 'metric_name', 'calculation_version', name=op.f('uq_employee_metrics_submission_id_metric_name_calculation_version'))
    )
    with op.batch_alter_table('employee_metrics', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_employee_metrics_employee_id'), ['employee_id'], unique=False)

    op.create_table('survey_responses',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('submission_id', sa.Integer(), nullable=False),
    sa.Column('question_id', sa.Integer(), nullable=False),
    sa.Column('numeric_value', sa.Float(), nullable=True),
    sa.Column('score', sa.Float(), nullable=True),
    sa.Column('answer_category', sa.String(length=64), nullable=True),
    sa.Column('choices', sa.JSON(), nullable=False),
    sa.Column('text_value', sa.Text(), nullable=True),
    sa.CheckConstraint('score IS NULL OR (score >= 0 AND score <= 100)', name=op.f('ck_survey_responses_score_range')),
    sa.ForeignKeyConstraint(['question_id'], ['questions.id'], name=op.f('fk_survey_responses_question_id_questions')),
    sa.ForeignKeyConstraint(['submission_id'], ['submissions.id'], name=op.f('fk_survey_responses_submission_id_submissions'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_survey_responses')),
    sa.UniqueConstraint('submission_id', 'question_id', name=op.f('uq_survey_responses_submission_id_question_id'))
    )
    op.create_table('text_classifications',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('response_id', sa.Integer(), nullable=False),
    sa.Column('factor', sa.String(length=64), nullable=False),
    sa.Column('confidence', sa.Float(), nullable=False),
    sa.Column('sentiment', sa.String(length=16), nullable=True),
    sa.Column('algorithm_version', sa.String(length=64), nullable=False),
    sa.Column('needs_review', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint('confidence >= 0 AND confidence <= 1', name=op.f('ck_text_classifications_confidence_range')),
    sa.ForeignKeyConstraint(['response_id'], ['survey_responses.id'], name=op.f('fk_text_classifications_response_id_survey_responses'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_text_classifications'))
    )
    with op.batch_alter_table('text_classifications', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_text_classifications_response_id'), ['response_id'], unique=False)



def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('text_classifications', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_text_classifications_response_id'))

    op.drop_table('text_classifications')
    op.drop_table('survey_responses')
    with op.batch_alter_table('employee_metrics', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_employee_metrics_employee_id'))

    op.drop_table('employee_metrics')
    op.drop_table('consistency_flags')
    with op.batch_alter_table('submissions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_submissions_team_id_snapshot'))

    op.drop_table('submissions')
    op.drop_table('recommendations')
    with op.batch_alter_table('predictions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_predictions_employee_id'))

    op.drop_table('predictions')
    with op.batch_alter_table('attrition_events', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_attrition_events_employee_id'))

    op.drop_table('attrition_events')
    op.drop_table('user_teams')
    op.drop_table('hr_initiatives')
    op.drop_table('employees')
    op.drop_table('teams')
    op.drop_table('surveys')
    op.drop_table('questions')
    op.drop_table('model_versions')
    with op.batch_alter_table('import_logs', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_import_logs_file_sha256'))

    op.drop_table('import_logs')
    with op.batch_alter_table('audit_log', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_audit_log_occurred_at'))
        batch_op.drop_index(batch_op.f('ix_audit_log_action'))

    op.drop_table('audit_log')
    op.drop_table('users')
    op.drop_table('methodology_versions')
