"""The room's rules that need no database: tokens, PINs, roles, the clock."""

from datetime import UTC, date, datetime

import pytest

from potluck.room import clock, tokens
from potluck.room.permissions import ACTIONS, Capability, Role, can


def test_member_token_round_trips():
    token = tokens.issue_member_token(7, 3, tokens.hash_device("device-abc-1234567"))
    claims = tokens.read_member_token(token)
    assert (claims.person_id, claims.group_id) == (7, 3)
    assert claims.device_key_hash == tokens.hash_device("device-abc-1234567")


def test_tampered_token_is_rejected():
    token = tokens.issue_member_token(7, 3, "x" * 64)
    body, sig = token.split(".")
    forged = tokens._b64(b'{"d":"' + b"x" * 64 + b'","g":3,"p":8,"v":1}')
    with pytest.raises(tokens.InvalidToken):
        tokens.read_member_token(f"{forged}.{sig}")
    with pytest.raises(tokens.InvalidToken):
        tokens.read_member_token("not-a-token")


def test_a_stream_ticket_is_not_a_member_token():
    """Domain separation: one kind of signed string can't stand in for another."""
    ticket = tokens.issue_stream_ticket(7)
    with pytest.raises(tokens.InvalidToken):
        tokens.read_member_token(ticket)


def test_stream_ticket_expires():
    ticket = tokens.issue_stream_ticket(7, now=1_000_000)
    assert tokens.read_stream_ticket(ticket, now=1_000_000 + 60) == 7
    with pytest.raises(tokens.InvalidToken):
        tokens.read_stream_ticket(ticket, now=1_000_000 + tokens.TICKET_TTL_SECONDS + 1)


def test_pin_hashing():
    stored = tokens.hash_pin("4821")
    assert tokens.check_pin("4821", stored)
    assert not tokens.check_pin("4822", stored)
    assert tokens.hash_pin("4821") != stored  # salted
    assert not tokens.check_pin("4821", "garbage")


def test_only_flatmates_touch_money_and_access():
    for capability in (
        Capability.CONFIRM_ORDER,
        Capability.CHANGE_ADDRESS,
        Capability.CHANGE_PAYMENT,
        Capability.INVITE_GUESTS,
        Capability.RESET_DEVICE,
        Capability.SETTLE_SPLIT,
    ):
        assert can(Role.FLATMATE, capability)
        assert not can(Role.REGULAR_GUEST, capability)
        assert not can(Role.ONE_TIME_GUEST, capability)
    for role in Role:
        assert can(role, Capability.POST)
    assert not can("landlord", Capability.POST)


def test_the_vote_buttons():
    assert ACTIONS == ("in", "skip", "cook", "order", "out")


def test_a_night_runs_past_midnight():
    # Asia/Kolkata is UTC+5:30; nights end at 04:00 local.
    at_11pm = datetime(2026, 12, 6, 17, 30, tzinfo=UTC)  # 23:00 IST, Dec 6
    at_1am = datetime(2026, 12, 6, 19, 30, tzinfo=UTC)  # 01:00 IST, Dec 7
    at_5am = datetime(2026, 12, 6, 23, 30, tzinfo=UTC)  # 05:00 IST, Dec 7
    assert clock.room_date(at_11pm) == date(2026, 12, 6)
    assert clock.room_date(at_1am) == date(2026, 12, 6)
    assert clock.room_date(at_5am) == date(2026, 12, 7)


def test_night_end_is_four_am_local_the_next_day():
    end = clock.night_end(date(2026, 12, 6))
    assert end == datetime(2026, 12, 6, 22, 30, tzinfo=UTC)  # 04:00 IST, Dec 7


def test_the_old_gate_model_name_still_works(monkeypatch):
    from potluck.config import Settings

    monkeypatch.delenv("CLASSIFIER_MODEL", raising=False)
    monkeypatch.setenv("GATE_MODEL", "openai:gpt-4.1-nano")
    assert Settings(_env_file=None).classifier_model == "openai:gpt-4.1-nano"
    monkeypatch.setenv("CLASSIFIER_MODEL", "anthropic:claude-haiku-4-5")
    assert Settings(_env_file=None).classifier_model == "anthropic:claude-haiku-4-5"
