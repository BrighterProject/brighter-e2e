"""Helpers to create properties (with the required bg translation) via the API."""

from __future__ import annotations

import datetime as dt
import os
import uuid
from typing import Any

import httpx

from e2e import users
from e2e.http import make_client


def _approve_property(property_id: str) -> None:
    """Approve a freshly-created listing (admin-only) so it becomes bookable.

    New properties are persisted as ``pending_approval``; bookings-ms refuses to
    book anything that is not ``active``. An admin PATCHes the status to active.
    """
    with make_client() as admin:
        users.login(admin, os.environ["E2E_ADMIN_USER"], os.environ["E2E_ADMIN_PASS"])
        resp = admin.patch(
            f"/properties/{property_id}/status", json={"status": "active"}
        )
        resp.raise_for_status()


def create_property(
    owner_client: httpx.Client,
    cancellation_policy: str = "free",
    *,
    approve: bool = True,
) -> dict[str, Any]:
    """Create a minimal valid property owned by the logged-in owner.

    Args:
        owner_client: Authenticated client for the property owner.
        cancellation_policy: One of "free", "moderate", "strict".
        approve: When True, an admin approves the listing so it is bookable.

    Returns:
        The created property record.
    """
    payload = {
        "property_type": "apartment",
        "status": "active",
        "city": "Sofia",
        "region_code": "SFO",
        "settlement_ekatte": "68134",
        "registration_number": f"E2E-{uuid.uuid4().hex[:12]}",
        "latitude": 42.6977,
        "longitude": 23.3219,
        "currency": "EUR",
        "bedrooms": 1,
        "bathrooms": 1,
        "beds": 1,
        "max_guests": 2,
        "amenities": ["wifi"],
        "has_parking": False,
        "min_nights": 1,
        "cancellation_policy": cancellation_policy,
        # Default to cash-only: card/bank_transfer require Stripe capabilities
        # (Connect account / bank details) the owner hasn't set up. stripe-mock
        # can't emulate Connect v2 accounts (see test_connect_onboard_via_stripe_v2
        # xfail), so this is the only accepted_methods value every owner satisfies.
        "payment_config": {"accepted_methods": ["cash"], "deposit_pct": 100},
        "translations": [
            {
                "locale": "bg",
                "name": "Тестов апартамент",
                "description": "Описание на тестов апартамент за e2e.",
                "address": "ул. Тестова 1, София",
            },
            {
                "locale": "en",
                "name": "Test apartment",
                "description": "An end-to-end test apartment description.",
                "address": "1 Test St, Sofia",
            },
        ],
    }
    resp = owner_client.post("/properties/", json=payload)
    resp.raise_for_status()
    record = resp.json()
    # Pricing is per-date calendar-only: price every night across the booking
    # horizon in one bulk upsert so the stay is fully priced. bookings-ms rejects
    # unpriced nights (409), and unpriced properties are hidden from public
    # listings, so this is required for the property to be bookable and visible.
    today = dt.date.today()
    price_resp = owner_client.put(
        f"/properties/{record['id']}/pricing/dates",
        json={
            "start_date": today.isoformat(),
            "end_date": (today + dt.timedelta(days=365)).isoformat(),
            "price": "80.00",
        },
    )
    price_resp.raise_for_status()
    if approve:
        _approve_property(record["id"])
    return record
