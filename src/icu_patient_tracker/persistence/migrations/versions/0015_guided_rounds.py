"""Add synchronized guided day and overnight rounds records."""

import sqlalchemy as sa
from alembic import op

revision = "0015_guided_rounds"
down_revision = "0014_clinical_sync"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "round_patient_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "patient_id",
            sa.Uuid(),
            sa.ForeignKey("patients.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "hospital_day_id", sa.Uuid(), sa.ForeignKey("hospital_days.id", ondelete="SET NULL")
        ),
        sa.Column("shift_id", sa.Uuid(), nullable=False),
        sa.Column("shift_type", sa.String(16), nullable=False),
        sa.Column("started_at", sa.String(40), nullable=False),
        sa.Column("ended_at", sa.String(40)),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("segment", sa.Integer(), nullable=False),
        sa.UniqueConstraint("patient_id", "shift_id", "segment", name="uq_round_patient_segment"),
    )
    op.create_index("ix_round_patient_reviews_shift_id", "round_patient_reviews", ["shift_id"])
    op.create_table(
        "round_passes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "review_id",
            sa.Uuid(),
            sa.ForeignKey("round_patient_reviews.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("reviewed_at", sa.String(40), nullable=False),
        sa.Column("confirmations_json", sa.Text(), nullable=False),
        sa.Column("review_update", sa.Text(), nullable=False),
        sa.Column("warnings_acknowledged", sa.Boolean(), nullable=False),
        sa.Column("next_check_at", sa.String(40)),
        sa.Column("recheck_task_id", sa.Uuid()),
        sa.Column("published_at", sa.String(40)),
    )
    op.create_table(
        "round_notes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "review_id",
            sa.Uuid(),
            sa.ForeignKey("round_patient_reviews.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("occurred_at", sa.String(40), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
    )
    op.create_table(
        "round_promotions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "note_id",
            sa.Uuid(),
            sa.ForeignKey("round_notes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("destination", sa.String(32), nullable=False),
        sa.Column("target_id", sa.Uuid()),
        sa.Column("promoted_at", sa.String(40), nullable=False),
        sa.Column("published_at", sa.String(40)),
        sa.UniqueConstraint("note_id", "destination", "target_id", name="uq_round_promotion"),
    )


def downgrade() -> None:
    op.drop_table("round_promotions")
    op.drop_table("round_notes")
    op.drop_table("round_passes")
    op.drop_index("ix_round_patient_reviews_shift_id", table_name="round_patient_reviews")
    op.drop_table("round_patient_reviews")
