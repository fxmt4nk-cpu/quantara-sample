"""Phase 4 research schema and role isolation."""

from alembic import op

revision = "0005_phase_4_research_isolation"
down_revision = "0004_phase_4_experiment_metrics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'quantara_research') THEN
                CREATE ROLE quantara_research
                    WITH LOGIN PASSWORD 'research_only_dev_pwd_rotate_in_prod';
            END IF;
        END
        $$;

        GRANT CONNECT ON DATABASE quantara_dev, quantara_test TO quantara_research;

        GRANT USAGE ON SCHEMA research, experiments, journal, system, audit
            TO quantara_research;
        GRANT SELECT ON ALL TABLES IN SCHEMA research, experiments, journal, system, audit
            TO quantara_research;

        ALTER DEFAULT PRIVILEGES IN SCHEMA research, experiments, journal, system, audit
            GRANT SELECT ON TABLES TO quantara_research;

        REVOKE ALL ON SCHEMA market FROM quantara_research;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER DEFAULT PRIVILEGES IN SCHEMA research, experiments, journal, system, audit
            REVOKE SELECT ON TABLES FROM quantara_research;

        REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA research, experiments, journal, system, audit
            FROM quantara_research;

        REVOKE ALL ON SCHEMA research, experiments, journal, system, audit
            FROM quantara_research;
        DO $$
        BEGIN
            EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM quantara_research', current_database());
            DROP ROLE IF EXISTS quantara_research;
        EXCEPTION WHEN dependent_objects_still_exist THEN
            NULL;
        END $$;
        """
    )
