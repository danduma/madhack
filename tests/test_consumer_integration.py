from tests.support import (
    FakeHandler,
    FakeSession,
    build_chat_message,
    build_connected_agent,
    run_async,
)


def test_consumer_builds_two_recovery_options(monkeypatch):
    from consumer import main as consumer_main

    def ask_agent(slug: str, prompt: str, timeout=None):
        if "tour" in slug:
            if "rescheduled" in prompt.lower() or "reschedule" in prompt.lower():
                return """
                {
                  "status": "success",
                  "action": "reschedule_booking",
                  "summary": "Booking tour_abc moved to 08:30 for an 8 EUR fee.",
                  "results": [{"id":"act_205","name":"Sunrise Retiro Photo Walk","start_time":"08:30","duration_minutes":60,"price_eur":12,"location":"Retiro Park","cancellable":true,"reschedulable":true,"booking_status":"rescheduled","fee_eur":8,"notes":"Rescheduled to the next suitable morning activity."}]
                }
                """
            return """
            {
              "status": "success",
              "action": "search_activities",
              "summary": "Found 2 activities after 21:30 under 30 EUR.",
              "results": [{"id":"act_203","name":"Late Tapas Crawl","city":"Madrid","start_time":"21:45","duration_minutes":90,"price_eur":28,"location":"Plaza Mayor","cancellable":true,"reschedulable":false,"booking_status":"available","notes":"Good fit for late arrival"}]
            }
            """
        if "restaurant" in slug:
            return '{"status":"success","action":"restaurant_recovery","summary":"Dinner can be moved to 21:30.","results":[{"name":"Casa Lucia","start_time":"21:30","price_eur":0,"notes":"Reservation moved later."}]}'
        if "hotel" in slug:
            return '{"status":"success","action":"hotel_check","summary":"Late check-in is accepted until 23:30.","results":[{"booking_status":"held","notes":"No hotel change needed."}]}'
        raise RuntimeError(f"Unexpected provider slug: {slug}")

    providers = [
        build_connected_agent("tours-recovery-provider", "Tours Recovery Provider", "tours and activities provider"),
        build_connected_agent("restaurant-partner", "Restaurant Partner", "restaurant and dinner reservations"),
        build_connected_agent("hotel-partner", "Hotel Partner", "hotel late check-in support"),
    ]
    session = FakeSession(available_agents=providers, ask_agent_impl=ask_agent)
    monkeypatch.setattr(consumer_main, "OrcaHandler", lambda: FakeHandler(session))
    consumer_main.PENDING_PLANS.clear()

    message = (
        "My train to Madrid is delayed by 3 hours. I'll miss my 20:30 walking tour "
        "and probably dinner. Please fix tonight, keep extra cost under 80 EUR, "
        "and avoid changing my hotel."
    )
    run_async(consumer_main.process_message(build_chat_message(message, thread_id="integration-consumer")))

    response = session.streamed[-1]
    assert "What changed:" in response
    assert "Option A" in response
    assert "Option B" in response
    assert "approve option A" in response
    pending = consumer_main.PENDING_PLANS["integration-consumer"]
    assert len(pending["options"]) == 2


def test_consumer_approval_executes_only_selected_option(monkeypatch):
    from consumer import main as consumer_main

    recorded = []

    def ask_agent(slug: str, prompt: str, timeout=None):
        recorded.append((slug, prompt))
        return '{"status":"success","action":"confirmation","summary":"Provider action confirmed.","results":[]}'

    session = FakeSession(available_agents=[], ask_agent_impl=ask_agent)
    monkeypatch.setattr(consumer_main, "OrcaHandler", lambda: FakeHandler(session))
    consumer_main.PENDING_PLANS["approval-thread"] = {
        "request": {"disruption_type": "delay"},
        "recommendation": "A",
        "options": [
            {
                "id": "A",
                "description": "Option A description",
                "actions": [
                    {"provider_slug": "tours-recovery-provider", "prompt": "Cancel booking `tour_abc`."},
                    {"provider_slug": "tours-recovery-provider", "prompt": "Book activity `act_203`."},
                ],
            },
            {
                "id": "B",
                "description": "Option B description",
                "actions": [{"provider_slug": "tours-recovery-provider", "prompt": "Reschedule booking `tour_abc`."}],
            },
        ],
    }

    run_async(
        consumer_main.process_message(
            build_chat_message("approve option A", thread_id="approval-thread")
        )
    )

    response = session.streamed[-1]
    assert "Option A is now active" in response
    assert len(recorded) == 2
    assert all("Reschedule booking" not in prompt for _, prompt in recorded)
    assert "approval-thread" not in consumer_main.PENDING_PLANS


def test_consumer_falls_back_to_local_provider_when_mesh_call_fails(monkeypatch):
    from consumer import main as consumer_main

    providers = [
        build_connected_agent("team3-tours-recovery-provider-dan", "Tours Recovery Provider", "tours and activities provider"),
    ]

    def ask_agent(slug: str, prompt: str, timeout=None):
        raise RuntimeError("mesh call failed")

    class FakeHttpResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "content": """
                {
                  "status": "success",
                  "action": "search_activities",
                  "summary": "Found 1 activity after fallback.",
                  "results": [{"id":"act_203","name":"Late Tapas Crawl","city":"Madrid","start_time":"21:45","duration_minutes":90,"price_eur":28,"location":"Plaza Mayor","cancellable":true,"reschedulable":false,"booking_status":"available","notes":"Good fit for late arrival"}]
                }
                """
            }

    session = FakeSession(available_agents=providers, ask_agent_impl=ask_agent)
    monkeypatch.setattr(consumer_main, "OrcaHandler", lambda: FakeHandler(session))
    monkeypatch.setattr(consumer_main.httpx, "post", lambda *args, **kwargs: FakeHttpResponse())
    consumer_main.PENDING_PLANS.clear()

    message = "My train to Madrid is delayed by 3 hours. Please fix tonight under 80 EUR."
    run_async(consumer_main.process_message(build_chat_message(message, thread_id="fallback-thread")))

    response = session.streamed[-1]
    assert "Late Tapas Crawl" in response
    pending = consumer_main.PENDING_PLANS["fallback-thread"]
    assert len(pending["options"]) == 2
