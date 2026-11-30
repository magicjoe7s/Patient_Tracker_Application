"""Track explicit daily relevance review without changing clinical status."""

import sqlalchemy as sa
from alembic import op

revision = "0018_problem_review"
down_revision = "0017_care_modes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("problems", sa.Column("relevance_reviewed_at", sa.String(40), nullable=True))
    op.add_column(
        "hospital_days",
        sa.Column("problem_review_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.execute(sa.text("UPDATE hospital_days SET problem_review_enabled = 0"))
    op.execute(
        sa.text(
            "UPDATE hospital_days SET problem_review_enabled = 1 "
            "WHERE patient_id IN (SELECT id FROM patients "
            "WHERE care_mode = 'icu' AND admission_status = 'admitted') "
            "AND calendar_date = (SELECT MAX(other.calendar_date) FROM hospital_days AS other "
            "WHERE other.patient_id = hospital_days.patient_id)"
        )
    )


def downgrade() -> None:
    op.drop_column("hospital_days", "problem_review_enabled")
    op.drop_column("problems", "relevance_reviewed_at")
