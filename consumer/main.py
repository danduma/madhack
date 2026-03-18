import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from orca import ChatHistoryHelper, ChatMessage, OrcaHandler, create_agent_app

logger = logging.getLogger(__name__)

DEFAULT_CITY = "Madrid"
DEFAULT_DATE = "2026-03-21"
DEFAULT_BUDGET = 80
DEFAULT_ARRIVAL_TIME = "21:15"
LOCAL_PROVIDER_URL = "http://127.0.0.1:8000/api/v1/send_message"
DEFAULT_ITINERARY = {
    "arrival_time": "18:00",
    "dinner_time": "19:00",
    "tour_time": "20:30",
    "hotel_checkin_by": "22:00",
    "bookings": [
        {
            "booking_id": "rest_demo",
            "provider_type": "restaurant",
            "name": "Casa Lucia Dinner",
            "time": "19:00",
            "status": "at_risk",
        },
        {
            "booking_id": "tour_abc",
            "provider_type": "tour",
            "name": "Old Town Night Walk",
            "time": "20:30",
            "status": "scheduled",
        },
        {
            "booking_id": "hotel_demo",
            "provider_type": "hotel",
            "name": "Hotel Centro Check-in",
            "time": "22:00",
            "status": "scheduled",
        },
    ],
}

PENDING_PLANS: dict[str, dict[str, Any]] = {}


@dataclass
class ProviderAgent:
    slug: str
    name: str
    description: str
    category: str


def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def first_non_empty(*values: Any) -> Any:
    for value in values:
        if value not in (None, "", [], {}):
            return value
    return None


def normalize_variables(raw_variables: Any) -> list[dict[str, str]]:
    if isinstance(raw_variables, dict):
        return [
            {"name": str(name), "value": "" if value is None else str(value)}
            for name, value in raw_variables.items()
        ]
    if isinstance(raw_variables, list):
        normalized = []
        for item in raw_variables:
            if isinstance(item, dict):
                name = first_non_empty(item.get("name"), item.get("key"))
                if name is None:
                    continue
                normalized.append(
                    {
                        "name": str(name),
                        "value": "" if item.get("value") is None else str(item.get("value", "")),
                    }
                )
            elif item is not None:
                normalized.append({"name": str(item), "value": ""})
        if normalized:
            return normalized
    return [{"name": "COMPAT_MODE", "value": "1"}]


def normalize_compat_payload(body: Any, request: Request) -> dict[str, Any]:
    if not isinstance(body, dict):
        body = {"message": normalize_text(body)}

    payload = body.copy()
    nested_payload = first_non_empty(payload.get("data"), payload.get("payload"))
    if isinstance(nested_payload, dict):
        merged_payload = nested_payload.copy()
        merged_payload.update({key: value for key, value in payload.items() if key not in {"data", "payload"}})
        payload = merged_payload

    message = first_non_empty(
        payload.get("message"),
        payload.get("content"),
        payload.get("text"),
        payload.get("body"),
        payload.get("prompt"),
        body.get("message"),
        body.get("content"),
    )
    thread_id = first_non_empty(
        payload.get("thread_id"),
        payload.get("threadId"),
        payload.get("conversation_uuid"),
        payload.get("conversationUuid"),
        payload.get("session_id"),
        payload.get("sessionId"),
    )
    response_uuid = first_non_empty(payload.get("response_uuid"), payload.get("responseUuid"))
    message_uuid = first_non_empty(payload.get("message_uuid"), payload.get("messageUuid"))
    conversation_id = first_non_empty(payload.get("conversation_id"), payload.get("conversationId"))
    channel = first_non_empty(
        payload.get("channel"),
        payload.get("stream_token"),
        payload.get("streamToken"),
        thread_id,
    )
    callback_url = first_non_empty(
        payload.get("url"),
        payload.get("callback_url"),
        payload.get("callbackUrl"),
        payload.get("url_update"),
        payload.get("urlUpdate"),
        str(request.url),
    )

    try:
        conversation_id = int(conversation_id)
    except (TypeError, ValueError):
        conversation_id = 0

    normalized = payload.copy()
    normalized["thread_id"] = str(thread_id or uuid.uuid4())
    normalized["model"] = str(first_non_empty(payload.get("model"), payload.get("agent"), "compat"))
    normalized["message"] = normalize_text(message)
    normalized["conversation_id"] = conversation_id
    normalized["response_uuid"] = str(response_uuid or uuid.uuid4())
    normalized["message_uuid"] = str(message_uuid or uuid.uuid4())
    normalized["channel"] = str(channel or normalized["thread_id"])
    normalized["variables"] = normalize_variables(first_non_empty(payload.get("variables"), body.get("variables")))
    normalized["url"] = str(callback_url)
    normalized["response_mode"] = str(first_non_empty(payload.get("response_mode"), payload.get("responseMode"), "async"))
    normalized["stream_mode"] = bool(first_non_empty(payload.get("stream_mode"), payload.get("streamMode"), True))

    alias_map = {
        "user_id_external": ("userIdExternal",),
        "url_update": ("urlUpdate",),
        "url_upload": ("urlUpload",),
        "stream_url": ("streamUrl",),
        "stream_token": ("streamToken",),
        "project_id": ("projectId",),
        "project_system_message": ("projectSystemMessage",),
        "first_message": ("firstMessage",),
        "connected_agents": ("connectedAgents",),
        "knowledge_stores": ("knowledgeStores",),
    }
    for field_name, aliases in alias_map.items():
        if field_name in normalized:
            continue
        alias_value = first_non_empty(*(payload.get(alias) for alias in aliases))
        if alias_value is not None:
            normalized[field_name] = alias_value

    return normalized


def extract_message_text(data: ChatMessage) -> str:
    return normalize_text(getattr(data, "message", ""))


def extract_from_message_obj(message: Any) -> str:
    if isinstance(message, str):
        return normalize_text(message)
    if isinstance(message, dict):
        for key in ("content", "message", "text", "body"):
            if key in message and message[key]:
                value = message[key]
                if isinstance(value, list):
                    joined = " ".join(normalize_text(item.get("text", item)) for item in value)
                    return normalize_text(joined)
                return normalize_text(value)
        return normalize_text(message)
    for key in ("content", "message", "text", "body"):
        value = getattr(message, key, None)
        if value:
            if isinstance(value, list):
                joined = " ".join(normalize_text(getattr(item, "text", item)) for item in value)
                return normalize_text(joined)
            return normalize_text(value)
    return normalize_text(message)


def get_recent_history_text(data: ChatMessage) -> str:
    try:
        history = ChatHistoryHelper(data.chat_history)
        recent_messages = history.get_last_n_messages(10)
    except Exception:
        recent_messages = getattr(data, "chat_history", []) or []
    parts = [extract_from_message_obj(message) for message in recent_messages]
    return "\n".join(part for part in parts if part)


def parse_time(value: str) -> int | None:
    match = re.search(r"\b(\d{1,2}):(\d{2})\b", value or "")
    if not match:
        return None
    hours = int(match.group(1))
    minutes = int(match.group(2))
    return hours * 60 + minutes


def minutes_to_time(total_minutes: int) -> str:
    hours = max(total_minutes, 0) // 60
    minutes = max(total_minutes, 0) % 60
    return f"{hours:02d}:{minutes:02d}"


def extract_budget(text: str) -> int:
    patterns = [
        r"under\s+(\d+)\s*(?:eur|euro|euros|€)",
        r"keep.*?(\d+)\s*(?:eur|euro|euros|€)",
        r"budget.*?(\d+)\s*(?:eur|euro|euros|€)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return int(match.group(1))
    return DEFAULT_BUDGET


def extract_city(text: str) -> str:
    known_cities = ("Madrid", "Barcelona", "Lisbon", "Seville", "Valencia")
    lowered = text.lower()
    for city in known_cities:
        if city.lower() in lowered:
            return city
    match = re.search(r"\bin\s+([A-Z][a-z]+)\b", text)
    if match:
        return match.group(1)
    return DEFAULT_CITY


def infer_arrival_time(text: str, history_text: str) -> str:
    time_matches = re.findall(r"\b(\d{1,2}:\d{2})\b", text)
    if "arrive" in text.lower() or "arrival" in text.lower():
        if time_matches:
            return time_matches[-1]

    delay_match = re.search(r"delayed?\s+by\s+(\d+)\s+hours?", text, re.IGNORECASE)
    if delay_match:
        base_time = parse_time(DEFAULT_ITINERARY["arrival_time"])
        if base_time is not None:
            return minutes_to_time(base_time + int(delay_match.group(1)) * 60)

    history_times = re.findall(r"\b(\d{1,2}:\d{2})\b", history_text)
    if history_times:
        return history_times[-1]
    return DEFAULT_ARRIVAL_TIME


def infer_date(text: str) -> str:
    if "tomorrow" in text.lower():
        return str(date.today())
    match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
    if match:
        return match.group(1)
    return DEFAULT_DATE


def detect_disruption_type(text: str) -> str:
    lowered = text.lower()
    if "cancel" in lowered:
        return "cancellation"
    if "miss" in lowered or "delayed" in lowered or "delay" in lowered:
        return "delay"
    return "recovery"


def build_itinerary(city: str, travel_date: str, arrival_time: str, budget_extra_eur: int, text: str) -> dict[str, Any]:
    itinerary = {
        "city": city,
        "date": travel_date,
        "new_arrival_time": arrival_time,
        "budget_extra_eur": budget_extra_eur,
        "constraints": {
            "avoid_hotel_change": "avoid changing my hotel" in text.lower() or "don't change my hotel" in text.lower(),
            "must_keep": [],
            "approval_required_over_eur": 0,
        },
        "bookings": [],
    }
    arrival_minutes = parse_time(arrival_time) or parse_time(DEFAULT_ARRIVAL_TIME) or 0
    for booking in DEFAULT_ITINERARY["bookings"]:
        booking_copy = dict(booking)
        booking_minutes = parse_time(booking_copy["time"]) or 0
        if arrival_minutes > booking_minutes and booking_copy["provider_type"] == "tour":
            booking_copy["status"] = "missed"
        elif arrival_minutes > booking_minutes and booking_copy["provider_type"] == "restaurant":
            booking_copy["status"] = "at_risk"
        elif arrival_minutes > booking_minutes and booking_copy["provider_type"] == "hotel":
            booking_copy["status"] = "needs_check"
        itinerary["bookings"].append(booking_copy)
    return itinerary


def parse_recovery_request(message_text: str, history_text: str) -> dict[str, Any]:
    city = extract_city(f"{message_text}\n{history_text}")
    travel_date = infer_date(message_text)
    arrival_time = infer_arrival_time(message_text, history_text)
    budget_extra_eur = extract_budget(message_text)
    itinerary = build_itinerary(city, travel_date, arrival_time, budget_extra_eur, message_text)
    affected_bookings = [booking for booking in itinerary["bookings"] if booking["status"] in {"missed", "at_risk", "needs_check"}]
    return {
        "disruption_type": detect_disruption_type(message_text),
        "city": city,
        "date": travel_date,
        "new_arrival_time": arrival_time,
        "budget_extra_eur": budget_extra_eur,
        "must_not_change": ["hotel"] if itinerary["constraints"]["avoid_hotel_change"] else [],
        "must_keep": [],
        "affected_bookings": affected_bookings,
        "itinerary": itinerary,
    }


def provider_category(agent: Any) -> str:
    combined = " ".join(
        normalize_text(getattr(agent, attr, "")) for attr in ("slug", "name", "description")
    ).lower()
    if any(keyword in combined for keyword in ("tour", "activity", "activities", "museum", "experience")):
        return "tour"
    if any(keyword in combined for keyword in ("restaurant", "dinner", "food", "cafe", "meal")):
        return "restaurant"
    if any(keyword in combined for keyword in ("hotel", "room", "check-in", "accommodation")):
        return "hotel"
    if any(keyword in combined for keyword in ("transfer", "transport", "train", "taxi", "car")):
        return "transport"
    return "other"


def collect_provider_agents(session: Any) -> list[ProviderAgent]:
    providers: list[ProviderAgent] = []
    for agent in getattr(session, "available_agents", []) or []:
        providers.append(
            ProviderAgent(
                slug=normalize_text(getattr(agent, "slug", "")),
                name=normalize_text(getattr(agent, "name", "")),
                description=normalize_text(getattr(agent, "description", "")),
                category=provider_category(agent),
            )
        )
    return [provider for provider in providers if provider.slug]


def parse_json_response(raw_response: Any) -> dict[str, Any]:
    if isinstance(raw_response, dict):
        return raw_response
    text = normalize_text(raw_response)
    if not text:
        return {"status": "error", "summary": "Empty response", "results": []}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"(\{.*\})", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass
    return {"status": "unstructured", "summary": text, "results": []}


def ask_provider(session: Any, provider: ProviderAgent, prompt: str) -> dict[str, Any]:
    def local_provider_fallback() -> dict[str, Any]:
        if provider.category != "tour":
            return {
                "status": "unavailable",
                "summary": f"{provider.slug} failed and no local fallback is configured for {provider.category}.",
                "results": [],
                "_provider_slug": provider.slug,
                "_provider_name": provider.name or provider.slug,
                "_provider_category": provider.category,
            }

        payload = {
            "thread_id": f"fallback-{uuid.uuid4()}",
            "model": "gpt-4o-mini",
            "message": prompt,
            "conversation_id": 1,
            "response_uuid": str(uuid.uuid4()),
            "message_uuid": str(uuid.uuid4()),
            "channel": f"fallback-{uuid.uuid4()}",
            "variables": [{"name": "DUMMY", "value": "1"}],
            "url": "http://127.0.0.1:8000",
            "response_mode": "sync",
            "stream_mode": False,
            "connected_agents": [],
            "chat_history": [],
        }
        try:
            response = httpx.post(LOCAL_PROVIDER_URL, json=payload, timeout=30)
            response.raise_for_status()
            body = response.json()
            parsed = parse_json_response(body.get("content", body))
            parsed["_provider_slug"] = provider.slug
            parsed["_provider_name"] = provider.name or provider.slug
            parsed["_provider_category"] = provider.category
            parsed["_fallback"] = "local_provider_http"
            return parsed
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "unavailable",
                "summary": f"{provider.slug} failed via Orca and local fallback also failed: {exc}",
                "results": [],
                "_provider_slug": provider.slug,
                "_provider_name": provider.name or provider.slug,
                "_provider_category": provider.category,
            }

    try:
        raw = session.ask_agent(provider.slug, prompt, timeout=90)
        parsed = parse_json_response(raw)
        parsed["_provider_slug"] = provider.slug
        parsed["_provider_name"] = provider.name or provider.slug
        parsed["_provider_category"] = provider.category
        return parsed
    except ValueError:
        return local_provider_fallback()
    except RuntimeError:
        return local_provider_fallback()


def query_providers(session: Any, request: dict[str, Any], providers: list[ProviderAgent]) -> dict[str, list[dict[str, Any]]]:
    arrival_time = request["new_arrival_time"]
    city = request["city"]
    budget = request["budget_extra_eur"]
    responses: dict[str, list[dict[str, Any]]] = {"tour": [], "restaurant": [], "hotel": [], "transport": []}

    for provider in providers:
        if provider.category == "tour":
            search_prompt = (
                f"A traveler will arrive in {city} at {arrival_time} instead of {DEFAULT_ITINERARY['arrival_time']}. "
                f"Their 20:30 activity is missed. Find replacement activities after {arrival_time} today under {budget} EUR. "
                "Return JSON with status, action, summary, and results using fields id, name, city, start_time, duration_minutes, "
                "price_eur, location, cancellable, reschedulable, booking_status, notes."
            )
            reschedule_prompt = (
                "Booking `tour_abc` can no longer be attended because of a train delay. "
                f"Can it be rescheduled after {arrival_time} today or tomorrow morning in {city}? "
                "Return status, action, summary, and results including any fee or refund details."
            )
            responses["tour"].append(ask_provider(session, provider, search_prompt))
            responses["tour"].append(ask_provider(session, provider, reschedule_prompt))
        elif provider.category == "restaurant":
            dinner_prompt = (
                f"A traveler now reaches {city} around {arrival_time} and will miss a 19:00 dinner reservation. "
                "Can the dinner be moved later tonight, or is there a nearby replacement under 35 EUR? "
                "Return a compact JSON summary with any timing and price details."
            )
            responses["restaurant"].append(ask_provider(session, provider, dinner_prompt))
        elif provider.category == "hotel":
            hotel_prompt = (
                f"A traveler expected at 18:00 now arrives at {arrival_time}. "
                "Can their hotel check-in still be honored after 22:00 without changing hotels? "
                "Return a compact JSON summary with status and notes."
            )
            responses["hotel"].append(ask_provider(session, provider, hotel_prompt))
        elif provider.category == "transport":
            transport_prompt = (
                f"A traveler arrives in {city} at {arrival_time}. "
                "Suggest the fastest station-to-hotel transfer option and extra cost in compact JSON."
            )
            responses["transport"].append(ask_provider(session, provider, transport_prompt))

    return responses


def get_best_result(response_group: list[dict[str, Any]], prefer_same_night: bool) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for response in response_group:
        for result in response.get("results", []) or []:
            result_copy = dict(result)
            result_copy["_provider_slug"] = response.get("_provider_slug")
            result_copy["_provider_name"] = response.get("_provider_name")
            candidates.append(result_copy)
    if not candidates:
        return None

    def sort_key(item: dict[str, Any]) -> tuple[int, int]:
        start_time = parse_time(str(item.get("start_time", "23:59"))) or 24 * 60
        price = int(item.get("price_eur", 999))
        if prefer_same_night:
            return (start_time, price)
        return (price, start_time)

    return sorted(candidates, key=sort_key)[0]


def get_reschedule_result(response_group: list[dict[str, Any]]) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for response in response_group:
        action = normalize_text(response.get("action", "")).lower()
        if "reschedule" not in action:
            continue
        for result in response.get("results", []) or []:
            result_copy = dict(result)
            result_copy["_provider_slug"] = response.get("_provider_slug")
            result_copy["_provider_name"] = response.get("_provider_name")
            candidates.append(result_copy)
    if not candidates:
        return None
    return sorted(candidates, key=lambda item: parse_time(str(item.get("start_time", "08:00"))) or 8 * 60)[0]


def build_checked_services(provider_responses: dict[str, list[dict[str, Any]]]) -> tuple[list[str], list[str]]:
    checked = []
    unavailable = []
    for category, responses in provider_responses.items():
        if not responses:
            continue
        if any(response.get("status") not in {"unavailable", "error"} for response in responses):
            checked.append(category)
        elif category:
            unavailable.append(category)
    return checked, unavailable


def create_option(
    option_id: str,
    strategy: str,
    description: str,
    extra_cost: int,
    added_wait_minutes: int,
    preserved_bookings: int,
    changed_items: int,
    actions: list[dict[str, str]],
) -> dict[str, Any]:
    score = preserved_bookings * 30 - extra_cost * 0.5 - added_wait_minutes * 0.2 - changed_items * 10
    return {
        "id": option_id,
        "strategy": strategy,
        "description": description,
        "extra_cost_eur": extra_cost,
        "added_wait_minutes": added_wait_minutes,
        "preserved_bookings": preserved_bookings,
        "changed_items": changed_items,
        "score": score,
        "actions": actions,
    }


def synthesize_options(request: dict[str, Any], provider_responses: dict[str, list[dict[str, Any]]]) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    checked, unavailable = build_checked_services(provider_responses)
    arrival_minutes = parse_time(request["new_arrival_time"]) or 0
    budget = request["budget_extra_eur"]

    late_activity = get_best_result(provider_responses["tour"], prefer_same_night=True)
    reschedule = get_reschedule_result(provider_responses["tour"])

    if late_activity:
        start_minutes = parse_time(str(late_activity.get("start_time", request["new_arrival_time"]))) or arrival_minutes
        option_a = create_option(
            option_id="A",
            strategy="lowest_extra_cost",
            description=(
                f"Cancel the missed walking tour and replace it with {late_activity.get('name', 'a late activity')} "
                f"at {late_activity.get('start_time', 'later tonight')}. Extra cost: {late_activity.get('price_eur', 0)} EUR."
            ),
            extra_cost=min(int(late_activity.get("price_eur", 0)), budget),
            added_wait_minutes=max(start_minutes - arrival_minutes, 0),
            preserved_bookings=2,
            changed_items=2,
            actions=[
                {
                    "provider_slug": late_activity.get("_provider_slug", ""),
                    "prompt": "Cancel booking `tour_abc`. Return cancellation status, refund amount, and confirmation ID.",
                },
                {
                    "provider_slug": late_activity.get("_provider_slug", ""),
                    "prompt": f"Book activity `{late_activity.get('id')}` for tonight. Return booking_status, booking_id, and confirmation summary.",
                },
            ],
        )
    else:
        option_a = create_option(
            option_id="A",
            strategy="lowest_extra_cost",
            description="Cancel the missed walking tour and leave tonight unbooked to avoid extra spend.",
            extra_cost=0,
            added_wait_minutes=0,
            preserved_bookings=1,
            changed_items=1,
            actions=[
                {
                    "provider_slug": provider_responses["tour"][0].get("_provider_slug", "") if provider_responses["tour"] else "",
                    "prompt": "Cancel booking `tour_abc`. Return cancellation status, refund amount, and confirmation ID.",
                }
            ],
        )

    if reschedule:
        fee = int(reschedule.get("fee_eur", 8))
        rescheduled_time = reschedule.get("start_time", "09:30")
        option_b = create_option(
            option_id="B",
            strategy="best_experience_under_budget",
            description=(
                f"Move the walking tour to {rescheduled_time} and keep tonight flexible. "
                f"Extra cost: {fee} EUR."
            ),
            extra_cost=min(fee, budget),
            added_wait_minutes=0,
            preserved_bookings=2,
            changed_items=1,
            actions=[
                {
                    "provider_slug": reschedule.get("_provider_slug", ""),
                    "prompt": (
                        "Reschedule booking `tour_abc` to the best next available slot tomorrow morning. "
                        "Return booking_status, booking_id, fee_eur, and summary."
                    ),
                }
            ],
        )
    elif late_activity:
        option_b = create_option(
            option_id="B",
            strategy="best_experience_under_budget",
            description=(
                f"Keep the evening active with {late_activity.get('name', 'a late activity')} and ask the provider for a premium confirmation. "
                f"Extra cost: {late_activity.get('price_eur', 0)} EUR."
            ),
            extra_cost=min(int(late_activity.get("price_eur", 0)), budget),
            added_wait_minutes=max((parse_time(str(late_activity.get("start_time", request["new_arrival_time"]))) or arrival_minutes) - arrival_minutes, 0),
            preserved_bookings=2,
            changed_items=2,
            actions=[
                {
                    "provider_slug": late_activity.get("_provider_slug", ""),
                    "prompt": f"Book activity `{late_activity.get('id')}` for tonight and include the strongest confirmation details you can return.",
                }
            ],
        )
    else:
        option_b = create_option(
            option_id="B",
            strategy="best_experience_under_budget",
            description="Cancel the missed tour and replace it with a self-guided evening, then retry activities tomorrow morning.",
            extra_cost=5,
            added_wait_minutes=0,
            preserved_bookings=1,
            changed_items=2,
            actions=[
                {
                    "provider_slug": provider_responses["tour"][0].get("_provider_slug", "") if provider_responses["tour"] else "",
                    "prompt": "Cancel booking `tour_abc`. Return cancellation status, refund amount, and confirmation ID.",
                }
            ],
        )

    return [option_a, option_b], checked, unavailable


def format_recovery_message(
    request: dict[str, Any],
    options: list[dict[str, Any]],
    checked: list[str],
    unavailable: list[str],
) -> tuple[str, str]:
    option_a, option_b = options
    recommendation = max(options, key=lambda item: item["score"])
    what_changed = (
        f"Your {request['disruption_type']} means the 20:30 walking tour is no longer feasible, "
        f"and the 19:00 dinner reservation is now at risk because you arrive around {request['new_arrival_time']}."
    )

    checked_text = ", ".join(checked) if checked else "the connected providers I could reach"
    unavailable_text = ""
    if unavailable:
        unavailable_text = f" I could not confirm: {', '.join(unavailable)}."

    message = "\n".join(
        [
            f"What changed: {what_changed}",
            f"What I checked: {checked_text}.{unavailable_text}",
            f"Option A ({option_a['strategy']}): {option_a['description']}",
            f"Option B ({option_b['strategy']}): {option_b['description']}",
            f"Recommendation: Option {recommendation['id']} is the best balance of preserved plans and extra cost.",
            "Approval prompt: Reply with `approve option A` or `approve option B` and I will confirm only that recovery path.",
        ]
    )
    return message, recommendation["id"]


def execute_option(session: Any, option: dict[str, Any]) -> list[str]:
    confirmations = []
    for action in option.get("actions", []):
        provider_slug = normalize_text(action.get("provider_slug"))
        prompt = normalize_text(action.get("prompt"))
        if not provider_slug or not prompt:
            continue
        try:
            raw_response = session.ask_agent(provider_slug, prompt, timeout=90)
            parsed = parse_json_response(raw_response)
            confirmations.append(
                f"{provider_slug}: {parsed.get('summary', normalize_text(raw_response))}"
            )
        except Exception as exc:  # noqa: BLE001
            confirmations.append(f"{provider_slug}: unable to confirm automatically ({exc}).")
    return confirmations


def approval_response(session: Any, data: ChatMessage, message_text: str) -> str:
    thread_id = normalize_text(getattr(data, "thread_id", "default"))
    pending = PENDING_PLANS.get(thread_id)
    if not pending:
        return "I do not have a pending rescue plan for this thread yet. Describe the disruption first, and I will build two recovery options."

    approval_match = re.search(r"approve option\s+([ab])", message_text, re.IGNORECASE)
    if not approval_match:
        return "I found a pending rescue plan, but I need `approve option A` or `approve option B` to act on it."

    option_id = approval_match.group(1).upper()
    selected_option = next((option for option in pending["options"] if option["id"] == option_id), None)
    if not selected_option:
        return "That option is not available anymore. Ask me to rebuild the rescue plan and I will refresh it."

    confirmations = execute_option(session, selected_option)
    PENDING_PLANS.pop(thread_id, None)
    confirmation_text = "\n".join(f"- {item}" for item in confirmations) if confirmations else "- No provider-side confirmation was required."
    return "\n".join(
        [
            f"What changed: I confirmed Option {option_id} and updated the disrupted plan.",
            f"What I checked: confirmations from {len(confirmations)} provider action(s).",
            f"Option A: {pending['options'][0]['description']}",
            f"Option B: {pending['options'][1]['description']}",
            f"Recommendation: Option {option_id} is now active.",
            "Approval prompt: Completed. Here are the confirmations:",
            confirmation_text,
        ]
    )


async def process_message(data: ChatMessage):
    handler = OrcaHandler()
    session = handler.begin(data)

    try:
        message_text = extract_message_text(data)
        if not message_text:
            session.stream("Tell me what disruption happened, and I will rebuild the evening with two recovery options.")
            session.close()
            return

        if re.search(r"approve option\s+[ab]", message_text, re.IGNORECASE):
            session.loading.start("confirming")
            confirmation = approval_response(session, data, message_text)
            session.loading.end("confirming")
            session.stream(confirmation)
            session.close()
            return

        session.loading.start("triaging-disruption")
        history_text = get_recent_history_text(data)
        request = parse_recovery_request(message_text, history_text)
        providers = collect_provider_agents(session)
        provider_responses = query_providers(session, request, providers)
        options, checked, unavailable = synthesize_options(request, provider_responses)
        response_text, recommendation = format_recovery_message(request, options, checked, unavailable)
        thread_id = normalize_text(getattr(data, "thread_id", "default"))
        PENDING_PLANS[thread_id] = {
            "request": request,
            "options": options,
            "recommendation": recommendation,
        }
        session.loading.end("triaging-disruption")
        session.stream(response_text)
        session.close()

    except Exception as e:  # noqa: BLE001
        logger.exception("Error processing message")
        session.error("Something went wrong.", exception=e)


def add_compat_routes(app):
    async def forward_to_send_message(request: Request):
        try:
            body = await request.json()
        except json.JSONDecodeError:
            body = {}
        normalized_body = normalize_compat_payload(body, request)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://compat") as client:
            response = await client.post("/api/v1/send_message", json=normalized_body)
        return JSONResponse(content=response.json(), status_code=response.status_code)

    app.add_api_route("/", forward_to_send_message, methods=["POST"], include_in_schema=False)
    app.add_api_route("/api/v1/agent/update", forward_to_send_message, methods=["POST"], include_in_schema=False)


app, orca = create_agent_app(
    process_message_func=process_message,
    title="Missed-Connection Rescue Agent",
    description="Travel recovery assistant that coordinates provider agents after delays and missed connections.",
)
add_compat_routes(app)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8001)
