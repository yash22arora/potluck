"""Tables.

Phase 2 added the three that OAuth needs; phase 1 adds the room: `groups`,
`people`, `guest_links` and `messages`. Phase 6 will add `facts` / `episodes`,
phase 7 `orders`, phase 7.5 `splits`. LangGraph's checkpointer manages its own
tables and is not modelled here.

Import every model in this module so `Base.metadata` is complete for Alembic.
"""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from potluck.db.base import Base


class SwiggyOAuthClient(Base):
    """The result of RFC 7591 dynamic client registration.

    Swiggy does not hand out a client_id in a dashboard — you register a client
    at runtime and it gives you one. Registration is tied to the exact redirect
    URI, so local and deployed each get their own row.
    """

    __tablename__ = "swiggy_oauth_clients"
    __table_args__ = (UniqueConstraint("issuer", "redirect_uri", name="uq_client_issuer_redirect"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    issuer: Mapped[str] = mapped_column(String(255))
    redirect_uri: Mapped[str] = mapped_column(String(500))
    client_id: Mapped[str] = mapped_column(String(255))
    client_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    registered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SwiggyAuthRequest(Base):
    """One in-flight authorization.

    Holds the PKCE verifier between the redirect out and the callback back. In
    the database rather than in memory because the two halves of the flow may
    be served by different workers, or by a container that restarted in between.
    """

    __tablename__ = "swiggy_auth_requests"

    state: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_key: Mapped[str] = mapped_column(String(128))
    code_verifier_enc: Mapped[str] = mapped_column(Text)
    redirect_uri: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed: Mapped[bool] = mapped_column(Boolean, default=False)


class SwiggyToken(Base):
    """One household member's Swiggy access token.

    `account_key` is who this token belongs to. For now there is one, "default";
    once the group has members it becomes the member id of the flatmate whose
    Swiggy account pays.

    There is no refresh token — Swiggy does not issue them in v1. When the
    5-day token expires the only cure is sending the human back through the
    browser, which is what `needs_reauth` exists to signal.
    """

    __tablename__ = "swiggy_tokens"

    account_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    access_token_enc: Mapped[str] = mapped_column(Text)
    token_type: Mapped[str] = mapped_column(String(32), default="Bearer")
    scope: Mapped[str | None] = mapped_column(String(255), nullable=True)
    obtained_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    needs_reauth: Mapped[bool] = mapped_column(Boolean, default=False)


# --- the room (phase 1) -------------------------------------------------------


class Group(Base):
    """A household. One invite link, one room per evening.

    `invite_code` is the flatmates' link. Anyone holding it sees the name
    picker, so it is shared in the flat's own chat and nowhere else; guests get
    a separate link that expires.
    """

    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    invite_code: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # Where food goes: a Swiggy address id and the tag people say ("Home").
    # Picked by a flatmate in the room and re-asked when it goes stale. Phase 6
    # moves it to the facts store. Personal data: never logged, never sent to a
    # model beyond the tag.
    delivery_address_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    delivery_address_tag: Mapped[str | None] = mapped_column(String(80), nullable=True)
    delivery_address_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Person(Base):
    """Anyone in a group's room: a flatmate or a guest.

    Roles are data, not code paths — permissions read `role` (see
    potluck/room/permissions.py).

    A name is claimed by the first device that taps it: `device_key_hash` is the
    SHA-256 of a random id that device generated, so the database never holds
    anything that could be replayed. Claiming from a second device needs the
    PIN if one is set, or a flatmate resetting the claim.
    """

    __tablename__ = "people"
    __table_args__ = (
        UniqueConstraint("group_id", "display_name", name="uq_person_group_name"),
        CheckConstraint(
            "role IN ('flatmate', 'regular_guest', 'one_time_guest')", name="ck_person_role"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), index=True)
    display_name: Mapped[str] = mapped_column(String(40))
    # flatmate | regular_guest | one_time_guest
    role: Mapped[str] = mapped_column(String(20))
    device_key_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pin_hash: Mapped[str | None] = mapped_column(String(200), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # One-time guests stop working when their night ends; everyone else is NULL.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    guest_link_id: Mapped[int | None] = mapped_column(
        ForeignKey("guest_links.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GuestLink(Base):
    """Tonight's way in for people who don't live here.

    Created by a flatmate, valid until the end of the night. After that the
    code still exists (one-time guests point at it) but joins through it fail.
    """

    __tablename__ = "guest_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey(
            "people.id", ondelete="SET NULL", use_alter=True, name="fk_guest_links_created_by"
        ),
        nullable=True,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Message(Base):
    """Everything said or tapped in a room, plus Potluck's own replies.

    `person_id` is NULL for Potluck. `client_msg_id` is generated by the
    sender's browser and is unique per person: a retried POST finds the row it
    already wrote instead of writing a second one. That one constraint is the
    whole of phase 1's idempotency story.
    """

    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("person_id", "client_msg_id", name="uq_message_person_client_id"),
        Index("ix_messages_room", "group_id", "room_date", "id"),
        CheckConstraint("kind IN ('text', 'action', 'potluck', 'answer')", name="ck_message_kind"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"))
    room_date: Mapped[date] = mapped_column(Date)
    person_id: Mapped[int | None] = mapped_column(
        ForeignKey("people.id", ondelete="SET NULL"), nullable=True
    )
    # text | action | potluck | answer
    kind: Mapped[str] = mapped_column(String(16))
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # action: in | skip | cook | order | out
    # answer: confirm | not_this | address | paid
    action: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # potluck: {"card": {...}} and/or {"closes": [card ids]}
    # answer:  {"card": id, "version": n, "payment"?, "address_id"?, "tag"?}
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    client_msg_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


__all__ = [
    "Base",
    "Group",
    "GuestLink",
    "Message",
    "Person",
    "SwiggyAuthRequest",
    "SwiggyOAuthClient",
    "SwiggyToken",
]
