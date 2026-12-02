"""Add Phase 4 experiment metrics table."""

from alembic import op

revision = "0004_phase_4_experiment_metrics"
down_revision = "0003_phase_3f_quality_severity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE experiments.experiment_metrics (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            experiment_id UUID NOT NULL REFERENCES experiments.experiments(id),
            metric_name TEXT NOT NULL,
            metric_value NUMERIC(38,18) NOT NULL,
            tolerance NUMERIC(38,18) NOT NULL,
            correction_of_id UUID REFERENCES experiments.experiment_metrics(id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (length(trim(metric_name)) > 0),
            CHECK (metric_value <> 'NaN'),
            CHECK (tolerance >= 0 AND tolerance <> 'NaN')
        );

        CREATE INDEX ix_experiment_metrics_experiment
            ON experiments.experiment_metrics (experiment_id, metric_name);

        GRANT SELECT, INSERT ON experiments.experiment_metrics TO quantara_app;
        REVOKE UPDATE, DELETE ON experiments.experiment_metrics FROM quantara_app;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS experiments.experiment_metrics;
        """
    )
