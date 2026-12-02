"""Allow Phase 3F quality decision severities."""

from alembic import op

revision = "0003_phase_3f_quality_severity"
down_revision = "0002_phase_3b_market_catalog"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_data_quality_severity", "data_quality_results", schema="market")
    op.create_check_constraint(
        "ck_data_quality_severity",
        "data_quality_results",
        "severity IS NULL OR severity IN "
        "('info', 'warning', 'error', 'critical', 'accept', 'reject')",
        schema="market",
    )


def downgrade() -> None:
    incompatible: int = (
        op.get_bind()
        .exec_driver_sql(
            """
        SELECT count(*)
        FROM market.data_quality_results
        WHERE severity IN ('accept', 'reject')
        """
        )
        .scalar_one()
    )
    if incompatible:
        raise RuntimeError(
            "Cannot downgrade Phase 3F quality severities while accept/reject evidence exists"
        )
    op.drop_constraint("ck_data_quality_severity", "data_quality_results", schema="market")
    op.create_check_constraint(
        "ck_data_quality_severity",
        "data_quality_results",
        "severity IS NULL OR severity IN ('info', 'warning', 'error', 'critical')",
        schema="market",
    )
