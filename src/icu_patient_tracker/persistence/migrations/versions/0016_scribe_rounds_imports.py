"""Store immutable scribe rounds imports and patient mappings."""

import sqlalchemy as sa
from alembic import op

revision = "0016_scribe_rounds_imports"
down_revision = "0015_guided_rounds"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "scribe_rounds_imports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("source_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("source_title", sa.String(255), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("rounds_date", sa.Date(), nullable=False),
        sa.Column("shift_type", sa.String(16), nullable=False),
        sa.Column("shift_id", sa.Uuid(), nullable=False),
        sa.Column("imported_at", sa.String(40), nullable=False),
    )
    op.create_index("ix_scribe_rounds_imports_shift_id", "scribe_rounds_imports", ["shift_id"])
    op.create_table(
        "scribe_rounds_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "import_id",
            sa.Uuid(),
            sa.ForeignKey("scribe_rounds_imports.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_order", sa.Integer(), nullable=False),
        sa.Column("service_name", sa.String(255), nullable=False),
        sa.Column("source_patient_name", sa.String(255), nullable=False),
        # These immutable audit identities must survive aggregate replacement saves.
        sa.Column("matched_patient_id", sa.Uuid()),
        sa.Column("hospital_day_id", sa.Uuid()),
        sa.Column("markdown_text", sa.Text(), nullable=False),
        sa.Column("plan_json", sa.Text(), nullable=False),
        sa.Column("task_ids_json", sa.Text(), nullable=False),
        sa.Column("applied_at", sa.String(40)),
    )
    op.create_index(
        "ix_scribe_rounds_entries_matched_patient_id",
        "scribe_rounds_entries",
        ["matched_patient_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_scribe_rounds_entries_matched_patient_id", table_name="scribe_rounds_entries")
    op.drop_table("scribe_rounds_entries")
    op.drop_index("ix_scribe_rounds_imports_shift_id", table_name="scribe_rounds_imports")
    op.drop_table("scribe_rounds_imports")
