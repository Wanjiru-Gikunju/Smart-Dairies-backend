"""home use: which milking it came from

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("home_use", sa.Column("session", sa.String(length=10), nullable=True))


def downgrade() -> None:
    op.drop_column("home_use", "session")
