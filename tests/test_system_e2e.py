import json

import httpx

from tests.support import (
    FakeHandler,
    FakeSession,
    build_chat_message,
    build_connected_agent,
    run_async,
    run_async_in_thread,
)


def test_apps_expose_expected_openapi_titles():
    from consumer.main import app as consumer_app
    from provider.main import app as provider_app

    async def run_checks():
        consumer_transport = httpx.ASGITransport(app=consumer_app)
        provider_transport = httpx.ASGITransport(app=provider_app)

        async with httpx.AsyncClient(transport=consumer_transport, base_url="http://consumer") as client:
            response = await client.get("/openapi.json")
            assert response.status_code == 200
            assert response.json()["info"]["title"] == "Missed-Connection Rescue Agent"

        async with httpx.AsyncClient(transport=provider_transport, base_url="http://provider") as client:
            response = await client.get("/openapi.json")
            assert response.status_code == 200
            assert response.json()["info"]["title"] == "Tours Recovery Provider"

    run_async(run_checks())


def test_end_to_end_consumer_to_provider_flow(monkeypatch):
    from consumer import main as consumer_main
    from provider import main as provider_main

    providers = [
        build_connected_agent("tours-recovery-provider", "Tours Recovery Provider", "tours and activities provider"),
        build_connected_agent("restaurant-partner", "Restaurant Partner", "restaurant and dinner reservations"),
        build_connected_agent("hotel-partner", "Hotel Partner", "hotel late check-in support"),
    ]

    def call_provider(prompt: str) -> str:
        provider_session = FakeSession()
        original_handler = provider_main.OrcaHandler
        try:
            monkeypatch.setattr(provider_main, "OrcaHandler", lambda: FakeHandler(provider_session))
            run_async_in_thread(
                provider_main.process_message(build_chat_message(prompt, thread_id="provider-thread"))
            )
            assert provider_session.streamed, "Provider did not stream a response"
            return provider_session.streamed[-1]
        finally:
            monkeypatch.setattr(provider_main, "OrcaHandler", original_handler)

    def ask_agent(slug: str, prompt: str, timeout=None):
        if slug == "tours-recovery-provider":
            return call_provider(prompt)
        if slug == "restaurant-partner":
            return json.dumps(
                {
                    "status": "success",
                    "action": "restaurant_recovery",
                    "summary": "Dinner can be moved to 21:30 near the station.",
                    "results": [
                        {
                            "name": "Casa Lucia",
                            "start_time": "21:30",
                            "price_eur": 0,
                            "notes": "Reservation moved later without fee.",
                        }
                    ],
                }
            )
        if slug == "hotel-partner":
            return json.dumps(
                {
                    "status": "success",
                    "action": "hotel_check",
                    "summary": "Late check-in is accepted until 23:30.",
                    "results": [{"booking_status": "held", "notes": "No hotel change required."}],
                }
            )
        raise RuntimeError(f"Unknown provider slug: {slug}")

    consumer_session = FakeSession(available_agents=providers, ask_agent_impl=ask_agent)
    monkeypatch.setattr(consumer_main, "OrcaHandler", lambda: FakeHandler(consumer_session))
    consumer_main.PENDING_PLANS.clear()

    disruption_prompt = (
        "My train to Madrid is delayed by 3 hours. I'll miss my 20:30 walking tour "
        "and probably dinner. Please fix tonight, keep extra cost under 80 EUR, "
        "and avoid changing my hotel."
    )
    run_async(consumer_main.process_message(build_chat_message(disruption_prompt, thread_id="e2e-thread")))

    first_response = consumer_session.streamed[-1]
    assert "What I checked:" in first_response
    assert "tour" in first_response and "restaurant" in first_response and "hotel" in first_response
    assert "Late Tapas Crawl" in first_response or "Sunrise Retiro Photo Walk" in first_response
    assert "approve option A" in first_response

    run_async(consumer_main.process_message(build_chat_message("approve option A", thread_id="e2e-thread")))

    approval_response = consumer_session.streamed[-1]
    assert "Option A is now active" in approval_response
    assert "tours-recovery-provider: Booking tour_abc cancelled with a full refund." in approval_response
