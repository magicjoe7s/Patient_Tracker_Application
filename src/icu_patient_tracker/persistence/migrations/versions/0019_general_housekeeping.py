"""Keep housekeeping in a General pile that belongs to no patient."""

import sqlalchemy as sa
from alembic import op

revision = "0019_general_housekeeping"
down_revision = "0018_problem_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing patient-owned housekeeping is moved by GeneralTaskService at
    # startup, through the normal task deletion path, so sync stays consistent.
    op.create_table(
        "general_tasks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("priority", sa.String(16), nullable=False),
        sa.Column("completed_at", sa.String(40)),
        sa.Column("created_at", sa.String(40), nullable=False),
        sa.Column("updated_at", sa.String(40), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("general_tasks")
