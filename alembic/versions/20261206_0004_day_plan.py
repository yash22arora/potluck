"""the day-plan graph: cards, answers to them, and the group's delivery address

Potluck's messages can now carry a card (a proposal, an address picker, a
payment prompt) in `payload`, and people answer cards with a new message kind,
`answer`, whose payload says which card and what they chose.

The delivery address is cached on the group (Swiggy address id + its tag + when
a flatmate last confirmed it). Phase 6 moves it into the facts store; until
then this is the one place it lives. LangGraph's own checkpoint tables are
created by `AsyncPostgresSaver.setup()` at startup, not here.

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "messages", sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )
    op.drop_constraint("ck_message_kind", "messages", type_="check")
    op.create_check_constraint(
        "ck_message_kind", "messages", "kind IN ('text', 'action', 'potluck', 'answer')"
    )
    op.add_column("groups", sa.Column("delivery_address_id", sa.String(64), nullable=True))
    op.add_column("groups", sa.Column("delivery_address_tag", sa.String(80), nullable=True))
    op.add_column(
        "groups",
        sa.Column("delivery_address_confirmed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("groups", "delivery_address_confirmed_at")
    op.drop_column("groups", "delivery_address_tag")
    op.drop_column("groups", "delivery_address_id")
    op.execute("DELETE FROM messages WHERE kind = 'answer'")
    op.drop_constraint("ck_message_kind", "messages", type_="check")
    op.create_check_constraint(
        "ck_message_kind", "messages", "kind IN ('text', 'action', 'potluck')"
    )
    op.drop_column("messages", "payload")
