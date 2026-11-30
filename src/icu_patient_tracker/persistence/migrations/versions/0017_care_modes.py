"""Add per-patient care modes and per-document EMR handoff state."""

import sqlalchemy as sa
from alembic import op

revision = "0017_care_modes"
down_revision = "0016_scribe_rounds_imports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("patients") as batch_op:
        batch_op.add_column(
            sa.Column("care_mode", sa.String(16), nullable=False, server_default="icu")
        )
    with op.batch_alter_table("soap_documents") as batch_op:
        batch_op.add_column(
            sa.Column("emr_uploaded", sa.Boolean(), nullable=False, server_default=sa.false())
        )
    op.execute(
        sa.text(
            "UPDATE soap_documents SET emr_uploaded = 1 "
            "WHERE document_type = 'daily' AND hospital_day_id IN "
            "(SELECT id FROM hospital_days WHERE emr_uploaded = 1)"
        )
    )


def downgrade() -> None:
    with op.batch_alter_table("soap_documents") as batch_op:
        batch_op.drop_column("emr_uploaded")
    with op.batch_alter_table("patients") as batch_op:
        batch_op.drop_column("care_mode")
