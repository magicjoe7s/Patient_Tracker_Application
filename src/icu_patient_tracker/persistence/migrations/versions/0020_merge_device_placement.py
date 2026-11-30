"""Join the v0.1.5 device-placement migration with the rounds/housekeeping chain.

Released v0.1.5 databases stop at ``0015_optional_device_placement``; development databases
stop at ``0019_general_housekeeping``. Both descend from ``0014_clinical_sync`` and touch
different tables, so upgrading either one applies the other branch and then this no-op merge.
"""

revision = "0020_merge_device_placement"
down_revision = ("0015_optional_device_placement", "0019_general_housekeeping")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
