"""What each role may do.

Roles are data on `Person`, not separate code paths: every check in the API
goes through `can()`, so a new capability is one line here rather than an `if`
scattered across handlers.

Guests can talk, vote and suggest. Anything that spends money, changes where
food goes, lets new people in, or touches someone else's access is for
flatmates only — the money is theirs.
"""

from enum import StrEnum


class Role(StrEnum):
    FLATMATE = "flatmate"
    REGULAR_GUEST = "regular_guest"
    ONE_TIME_GUEST = "one_time_guest"


class Capability(StrEnum):
    POST = "post"  # say something or tap a vote
    CONFIRM_ORDER = "confirm_order"  # Confirm / Not this / I've paid on a card
    CHANGE_ADDRESS = "change_address"  # pick where food goes
    CHANGE_PAYMENT = "change_payment"  # phase 7
    INVITE_GUESTS = "invite_guests"
    RESET_DEVICE = "reset_device"  # free up someone else's name claim
    SETTLE_SPLIT = "settle_split"  # phase 7.5


_EVERYONE = {Capability.POST}

_GRANTS: dict[Role, set[Capability]] = {
    Role.FLATMATE: set(Capability),
    Role.REGULAR_GUEST: _EVERYONE,
    Role.ONE_TIME_GUEST: _EVERYONE,
}

# The quick buttons in the room. Kept here because "what can a vote be" is a
# rule, not a UI detail — the API rejects anything else.
PRESENCE = ("in", "skip")  # am I eating tonight?
VOTES = ("cook", "order", "out")  # and if so, how?
ACTIONS = PRESENCE + VOTES

# Answers to Potluck's cards, and who may give them. Every one of them either
# spends money or decides where food goes, so all are flatmate-only.
ANSWERS: dict[str, Capability] = {
    "confirm": Capability.CONFIRM_ORDER,  # place it, paying this way
    "not_this": Capability.CONFIRM_ORDER,  # drop the proposal
    "paid": Capability.CONFIRM_ORDER,  # I've paid in my UPI app, check it
    "address": Capability.CHANGE_ADDRESS,  # deliver to this saved address
    "locate": Capability.CHANGE_ADDRESS,  # reorder the address card for where I am
}
PAYMENT_METHODS = ("UPI", "Cash")


def can(role: str, capability: Capability) -> bool:
    try:
        return capability in _GRANTS[Role(role)]
    except ValueError:
        return False  # an unknown role can do nothing
