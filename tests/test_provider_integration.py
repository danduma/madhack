import json

from tests.support import FakeHandler, FakeSession, build_chat_message, run_async


def test_provider_search_activities_returns_late_night_matches(monkeypatch):
    from provider import main as provider_main

    session = FakeSession()
    monkeypatch.setattr(provider_main, "OrcaHandler", lambda: FakeHandler(session))

    message = (
        "A traveler will arrive in Madrid at 21:15 instead of 18:00. "
        "Find replacement activities after 21:30 today under 30 EUR."
    )
    run_async(provider_main.process_message(build_chat_message(message)))

    payload = json.loads(session.streamed[-1])
    assert payload["status"] == "success"
    assert payload["action"] == "search_activities"
    assert any(item["id"] == "act_203" for item in payload["results"])
    assert all(item["price_eur"] <= 30 for item in payload["results"])


def test_provider_reschedule_booking_succeeds(monkeypatch):
    from provider import main as provider_main

    session = FakeSession()
    monkeypatch.setattr(provider_main, "OrcaHandler", lambda: FakeHandler(session))

    message = (
        "Booking `tour_abc` can no longer be attended because of a train delay. "
        "Can it be rescheduled after 21:30 today or tomorrow morning in Madrid?"
    )
    run_async(provider_main.process_message(build_chat_message(message, thread_id="reschedule")))

    payload = json.loads(session.streamed[-1])
    assert payload["status"] == "success"
    assert payload["action"] == "reschedule_booking"
    assert payload["results"][0]["booking_status"] == "rescheduled"
    assert payload["results"][0]["fee_eur"] == 8


def test_provider_rejects_non_cancellable_booking(monkeypatch):
    from provider import main as provider_main

    session = FakeSession()
    monkeypatch.setattr(provider_main, "OrcaHandler", lambda: FakeHandler(session))

    message = "Cancel booking `tour_fixed`. Return cancellation status, refund amount, and confirmation ID."
    run_async(provider_main.process_message(build_chat_message(message, thread_id="cancel-fixed")))

    payload = json.loads(session.streamed[-1])
    assert payload["status"] == "error"
    assert payload["action"] == "cancel_booking"
    assert payload["results"][0]["refund_amount_eur"] == 0
    assert "cannot be cancelled" in payload["summary"]
