"""diagnostic active run index

Revision ID: ff8bccdc7475
Revises: cc6c8f4d493e
Create Date: 2026-12-14 14:10:47.408688

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "ff8bccdc7475"
down_revision: str | None = "cc6c8f4d493e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTIVE_RUNS = sa.text("status IN ('queued', 'running')")


def upgrade() -> None:
    # A target can have at most one queued or running diagnostic. This closes the
    # race between two simultaneous "run now" requests.
    op.create_index(
        "uq_diagnostic_runs_active_target",
        "diagnostic_runs",
        ["target_id"],
        unique=True,
        postgresql_where=ACTIVE_RUNS,
    )


def downgrade() -> None:
    op.drop_index(
        "uq_diagnostic_runs_active_target",
        table_name="diagnostic_runs",
        postgresql_where=ACTIVE_RUNS,
    )
