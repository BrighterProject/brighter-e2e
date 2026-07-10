"""E2E: guest check-in flow (BTR-15).

Exercises the full public "lobby" surface against the live stack: owner
confirms a booking, the guest pulls the check-in link, an unauthenticated
holder of the token reads the roster and submits an encrypted guest identity,
the host reads it back decrypted, and the slot is cleared again. Also proves
the EGN-vs-gender cross-check and an invalid token are both rejected without
ever echoing the submitted EGN.
"""

from __future__ import annotations

import httpx

from e2e import bookings, config, internal, properties, users
from e2e.clients import mailpit
from e2e.http import make_client

# Valid BG EGN encoding DOB 1980-01-01, female (9th digit '3' is odd — see
# bookings-ms app/egn.py: even -> male, odd -> female).
_EGN = "8001010034"


def _guest_payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "first_name": "Ivan",
        "middle_name": "Petrov",
        "last_name": "Ivanov",
        "date_of_birth": "1980-01-01",
        "gender": "female",
        "citizenship": "BG",
        "document_type": "id_card",
        "document_number": "123456789",
        "document_issuing_country": "BG",
        "pin_egn": _EGN,
    }
    return {**base, **overrides}


def _confirmed_booking(
    owner: httpx.Client, property_id: str
) -> tuple[dict, dict[str, str]]:
    """Register a guest, book, and have the owner confirm the booking."""
    with make_client() as guest:
        rec = users.register_user(guest)
        users.login(guest, rec["username"], rec["password"])
        booking = bookings.create_booking(guest, property_id, email=rec["email"])
        resp = owner.patch(
            f"/bookings/{booking['id']}/status", json={"status": "confirmed"}
        )
        assert resp.status_code == 200
        # The guest owns the booking, so they can pull their own check-in link.
        link = guest.get(f"/bookings/{booking['id']}/checkin-link")
        assert link.status_code == 200, link.text
    return booking, link.json()


def test_checkin_full_lifecycle(
    owner_client: tuple[httpx.Client, dict[str, str]],
) -> None:
    owner, _ = owner_client
    prop = properties.create_property(owner)
    booking, link = _confirmed_booking(owner, prop["id"])
    token = link["token"]

    # Anyone holding the token — no auth — can read the roster.
    with make_client() as anon:
        roster = anon.get(f"/checkin/{token}")
        assert roster.status_code == 200, roster.text
        body = roster.json()
        total = body["total_slots"]
        assert body["filled_slots"] == 0
        assert all(slot["filled"] is False for slot in body["roster"])

        # Submit one guest identity — encrypted fields never come back.
        created = anon.post(f"/checkin/{token}/guests", json=_guest_payload())
        assert created.status_code == 201, created.text
        slot = created.json()
        assert slot["filled"] is True
        assert slot["first_name"] == "Ivan"
        assert "document_number" not in slot
        assert "pin_egn" not in slot
        guest_id = slot["guest_id"]

        # Roster now reflects the filled slot.
        after = anon.get(f"/checkin/{token}").json()
        assert after["filled_slots"] == 1

        # A single-guest booking is now full → further submits are rejected.
        if total == 1:
            full = anon.post(f"/checkin/{token}/guests", json=_guest_payload())
            assert full.status_code == 409

    # Host reads the FULL decrypted roster (audit-logged server-side).
    host_view = owner.get(f"/bookings/{booking['id']}/guests")
    assert host_view.status_code == 200, host_view.text
    guests = host_view.json()
    assert guests[0]["pin_egn"] == _EGN
    assert guests[0]["document_number"] == "123456789"

    # Anyone holding the token can clear a slot, freeing it back to "open".
    with make_client() as anon:
        cleared = anon.delete(f"/checkin/{token}/guests/{guest_id}")
        assert cleared.status_code == 204
        assert anon.get(f"/checkin/{token}").json()["filled_slots"] == 0


def test_checkin_egn_gender_mismatch_rejected_without_echo(
    owner_client: tuple[httpx.Client, dict[str, str]],
) -> None:
    owner, _ = owner_client
    prop = properties.create_property(owner)
    _, link = _confirmed_booking(owner, prop["id"])
    token = link["token"]

    with make_client() as anon:
        # EGN 8001010034 encodes FEMALE; submitting MALE must hard-fail (422)
        # and the response body must never contain the raw EGN.
        resp = anon.post(
            f"/checkin/{token}/guests", json=_guest_payload(gender="male")
        )
        assert resp.status_code == 422, resp.text
        assert _EGN not in resp.text


def test_checkin_invalid_token_rejected() -> None:
    with make_client() as anon:
        resp = anon.get("/checkin/not-a-real-token")
        assert resp.status_code == 401


def test_checkin_dispatch_job_sends_email_and_is_idempotent(
    owner_client: tuple[httpx.Client, dict[str, str]],
) -> None:
    """Exercises POST /internal/checkin/dispatch — the scheduled-job path the
    on-demand `GET /bookings/{id}/checkin-link` tests above never touch.

    Bookings are created starting tomorrow (see e2e.bookings.create_booking),
    which is within the dispatch job's default 2-day lead window, so a freshly
    confirmed booking is immediately eligible for dispatch.
    """
    owner, _ = owner_client
    prop = properties.create_property(owner)

    with make_client() as guest:
        rec = users.register_user(guest)
        users.login(guest, rec["username"], rec["password"])
        booking = bookings.create_booking(guest, prop["id"], email=rec["email"])
        resp = owner.patch(
            f"/bookings/{booking['id']}/status", json={"status": "confirmed"}
        )
        assert resp.status_code == 200

    first_run = internal.trigger_checkin_job("dispatch")
    assert first_run.returncode == 0, first_run.stderr

    msg = mailpit.wait_for_email(rec["email"], subject_contains="check-in")
    assert msg is not None

    # Idempotent: checkin_link_sent_at is now set for this booking, so a
    # second sweep must not send a duplicate email.
    second_run = internal.trigger_checkin_job("dispatch")
    assert second_run.returncode == 0, second_run.stderr

    with httpx.Client(base_url=config.MAILPIT_URL, timeout=5.0) as c:
        resp = c.get("/api/v1/search", params={"query": f"to:{rec['email']}"})
        resp.raise_for_status()
        messages = [
            m
            for m in resp.json().get("messages", [])
            if "check-in" in m.get("Subject", "")
        ]
        assert len(messages) == 1, (
            f"expected exactly one check-in email after two dispatch sweeps, got {len(messages)}"
        )
