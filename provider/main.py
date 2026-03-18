import json
import logging
import re
import uuid
from copy import deepcopy
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from orca import ChatMessage, OrcaHandler, create_agent_app

logger = logging.getLogger(__name__)

ACTIVITY_CATALOG = [
    {
        "id": "act_101",
        "name": "Old Town Night Walk",
        "city": "Madrid",
        "start_time": "20:30",
        "duration_minutes": 90,
        "price_eur": 24,
        "location": "Plaza Mayor",
        "cancellable": True,
        "reschedulable": True,
        "booking_status": "available",
        "notes": "Original evening walking tour.",
    },
    {
        "id": "act_203",
        "name": "Late Tapas Crawl",
        "city": "Madrid",
        "start_time": "21:45",
        "duration_minutes": 90,
        "price_eur": 28,
        "location": "Plaza Mayor",
        "cancellable": True,
        "reschedulable": False,
        "booking_status": "available",
        "notes": "Good fit for late arrival.",
    },
    {
        "id": "act_204",
        "name": "Moonlight Flamenco Session",
        "city": "Madrid",
        "start_time": "22:15",
        "duration_minutes": 75,
        "price_eur": 32,
        "location": "La Latina",
        "cancellable": True,
        "reschedulable": False,
        "booking_status": "available",
        "notes": "Indoor option for a delayed evening.",
    },
    {
        "id": "act_205",
        "name": "Sunrise Retiro Photo Walk",
        "city": "Madrid",
        "start_time": "08:30",
        "duration_minutes": 60,
        "price_eur": 12,
        "location": "Retiro Park",
        "cancellable": True,
        "reschedulable": True,
        "booking_status": "available",
        "notes": "Strong fallback for next morning.",
    },
    {
        "id": "act_206",
        "name": "Royal Palace Early Access",
        "city": "Madrid",
        "start_time": "09:30",
        "duration_minutes": 120,
        "price_eur": 18,
        "location": "Royal Palace",
        "cancellable": True,
        "reschedulable": True,
        "booking_status": "available",
        "notes": "Easy next-morning reschedule target.",
    },
    {
        "id": "act_207",
        "name": "Midnight Rooftop Views",
        "city": "Madrid",
        "start_time": "23:15",
        "duration_minutes": 45,
        "price_eur": 16,
        "location": "Gran Via",
        "cancellable": True,
        "reschedulable": False,
        "booking_status": "available",
        "notes": "Low-cost late-night option.",
    },
    {
        "id": "act_301",
        "name": "Gothic Quarter Twilight Walk",
        "city": "Barcelona",
        "start_time": "21:30",
        "duration_minutes": 90,
        "price_eur": 22,
        "location": "Gothic Quarter",
        "cancellable": True,
        "reschedulable": True,
        "booking_status": "available",
        "notes": "Alternative city example for demos.",
    },
]

BOOKINGS = {
    "tour_abc": {
        "booking_id": "tour_abc",
        "activity_id": "act_101",
        "name": "Old Town Night Walk",
        "city": "Madrid",
        "start_time": "20:30",
        "price_eur": 24,
        "cancellable": True,
        "reschedulable": True,
        "status": "confirmed",
    },
    "tour_fixed": {
        "booking_id": "tour_fixed",
        "activity_id": "act_204",
        "name": "Moonlight Flamenco Session",
        "city": "Madrid",
        "start_time": "22:15",
        "price_eur": 32,
        "cancellable": False,
        "reschedulable": False,
        "status": "confirmed",
    },
}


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


def parse_time(value: str) -> int | None:
    match = re.search(r"\b(\d{1,2}):(\d{2})\b", value or "")
    if not match:
        return None
    return int(match.group(1)) * 60 + int(match.group(2))


def city_from_text(text: str) -> str:
    for city in ("Madrid", "Barcelona", "Lisbon", "Seville", "Valencia"):
        if city.lower() in text.lower():
            return city
    return "Madrid"


def budget_from_text(text: str) -> int | None:
    match = re.search(r"under\s+(\d+)\s*(?:eur|euro|euros|€)", text, re.IGNORECASE)
    if match:
        return int(match.group(1))
    return None


def time_from_text(text: str, fallback: str = "00:00") -> str:
    match = re.search(r"\b(\d{1,2}:\d{2})\b", text)
    if match:
        return match.group(1)
    return fallback


def json_response(action: str, status: str, summary: str, results: list[dict[str, Any]]) -> str:
    return json.dumps(
        {
            "status": status,
            "action": action,
            "summary": summary,
            "results": results,
        },
        indent=2,
    )


def action_from_text(text: str) -> str:
    lowered = text.lower()
    if "cancel booking" in lowered:
        return "cancel_booking"
    if "reschedule booking" in lowered or "rescheduled" in lowered:
        return "reschedule_booking"
    if "book activity" in lowered:
        return "book_activity"
    if "availability" in lowered or "available" in lowered:
        return "check_availability"
    return "search_activities"


def serialize_activity(activity: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "id",
        "name",
        "city",
        "start_time",
        "duration_minutes",
        "price_eur",
        "location",
        "cancellable",
        "reschedulable",
        "booking_status",
        "notes",
    )
    return {field: activity.get(field) for field in fields}


def search_activities(message: str) -> str:
    city = city_from_text(message)
    after_time = parse_time(time_from_text(message, "00:00")) or 0
    budget = budget_from_text(message)

    matches = []
    for activity in ACTIVITY_CATALOG:
        if activity["city"] != city:
            continue
        if (parse_time(activity["start_time"]) or 0) < after_time:
            continue
        if budget is not None and int(activity["price_eur"]) > budget:
            continue
        matches.append(serialize_activity(activity))

    matches.sort(key=lambda item: ((parse_time(item["start_time"]) or 0), int(item["price_eur"])))
    if not matches:
        budget_text = f" under {budget} EUR" if budget is not None else ""
        return json_response(
            "search_activities",
            "no_match",
            f"No activities found in {city} after {time_from_text(message)}{budget_text}.",
            [],
        )

    return json_response(
        "search_activities",
        "success",
        f"Found {len(matches)} activities in {city} after {time_from_text(message)}.",
        matches[:4],
    )


def check_availability(message: str) -> str:
    activity_id_match = re.search(r"`?([a-z]+_\d+)`?", message, re.IGNORECASE)
    activity_id = activity_id_match.group(1) if activity_id_match else None

    matches = []
    for activity in ACTIVITY_CATALOG:
        if activity_id and activity["id"] != activity_id:
            continue
        if activity["booking_status"] == "available":
            matches.append(serialize_activity(activity))

    if not matches:
        return json_response(
            "check_availability",
            "no_match",
            "No matching available activities were found.",
            [],
        )

    return json_response(
        "check_availability",
        "success",
        f"Availability confirmed for {len(matches)} activity option(s).",
        matches[:3],
    )


def cancel_booking(message: str) -> str:
    booking_match = re.search(r"`?([a-z]+_[a-z0-9]+)`?", message, re.IGNORECASE)
    booking_id = booking_match.group(1) if booking_match else "tour_abc"
    booking = BOOKINGS.get(booking_id)
    if not booking:
        return json_response(
            "cancel_booking",
            "no_match",
            f"Booking {booking_id} was not found.",
            [],
        )

    if not booking.get("cancellable", False):
        return json_response(
            "cancel_booking",
            "error",
            f"Booking {booking_id} cannot be cancelled.",
            [
                {
                    "booking_id": booking_id,
                    "booking_status": booking["status"],
                    "refund_amount_eur": 0,
                    "confirmation_id": None,
                    "notes": "This fare is fixed and non-refundable.",
                }
            ],
        )

    booking["status"] = "cancelled"
    result = {
        "booking_id": booking_id,
        "booking_status": "cancelled",
        "refund_amount_eur": booking["price_eur"],
        "confirmation_id": f"cancel-{booking_id}",
        "notes": "Cancelled successfully after travel disruption.",
    }
    return json_response(
        "cancel_booking",
        "success",
        f"Booking {booking_id} cancelled with a full refund.",
        [result],
    )


def reschedule_booking(message: str) -> str:
    booking_match = re.search(r"`?([a-z]+_[a-z0-9]+)`?", message, re.IGNORECASE)
    booking_id = booking_match.group(1) if booking_match else "tour_abc"
    booking = BOOKINGS.get(booking_id)
    if not booking:
        return json_response(
            "reschedule_booking",
            "no_match",
            f"Booking {booking_id} was not found.",
            [],
        )

    if not booking.get("reschedulable", False):
        return json_response(
            "reschedule_booking",
            "error",
            f"Booking {booking_id} cannot be rescheduled. Cancellation is required.",
            [
                {
                    "booking_id": booking_id,
                    "booking_status": booking["status"],
                    "reschedulable": False,
                    "fee_eur": 0,
                    "notes": "Offer cancellation plus new activity search instead.",
                }
            ],
        )

    city = booking["city"]
    next_slots = [
        activity for activity in ACTIVITY_CATALOG
        if activity["city"] == city and activity["reschedulable"] and (parse_time(activity["start_time"]) or 0) >= parse_time("08:00")
    ]
    next_slots.sort(key=lambda item: parse_time(item["start_time"]) or 0)
    chosen = deepcopy(next_slots[0]) if next_slots else None
    if not chosen:
        return json_response(
            "reschedule_booking",
            "no_match",
            f"No replacement slots available for booking {booking_id}.",
            [],
        )

    booking["status"] = "rescheduled"
    booking["start_time"] = chosen["start_time"]
    booking["activity_id"] = chosen["id"]
    booking["name"] = chosen["name"]
    result = serialize_activity(chosen)
    result.update(
        {
            "booking_id": booking_id,
            "booking_status": "rescheduled",
            "fee_eur": 8,
            "notes": "Rescheduled to the next suitable morning activity.",
        }
    )
    return json_response(
        "reschedule_booking",
        "success",
        f"Booking {booking_id} moved to {chosen['start_time']} for an 8 EUR fee.",
        [result],
    )


def book_activity(message: str) -> str:
    activity_match = re.search(r"`?(act_\d+)`?", message, re.IGNORECASE)
    activity_id = activity_match.group(1) if activity_match else None
    activity = next((item for item in ACTIVITY_CATALOG if item["id"] == activity_id), None)
    if not activity:
        return json_response(
            "book_activity",
            "no_match",
            "The requested activity was not found.",
            [],
        )

    booking_id = f"book_{activity['id']}"
    BOOKINGS[booking_id] = {
        "booking_id": booking_id,
        "activity_id": activity["id"],
        "name": activity["name"],
        "city": activity["city"],
        "start_time": activity["start_time"],
        "price_eur": activity["price_eur"],
        "cancellable": activity["cancellable"],
        "reschedulable": activity["reschedulable"],
        "status": "confirmed",
    }
    result = serialize_activity(activity)
    result.update(
        {
            "booking_id": booking_id,
            "booking_status": "confirmed",
            "notes": "Booked successfully for disruption recovery.",
        }
    )
    return json_response(
        "book_activity",
        "success",
        f"Booked {activity['name']} starting at {activity['start_time']}.",
        [result],
    )


async def process_message(data: ChatMessage):
    handler = OrcaHandler()
    session = handler.begin(data)

    try:
        message = normalize_text(getattr(data, "message", ""))
        action = action_from_text(message)

        if action == "cancel_booking":
            response = cancel_booking(message)
        elif action == "reschedule_booking":
            response = reschedule_booking(message)
        elif action == "book_activity":
            response = book_activity(message)
        elif action == "check_availability":
            response = check_availability(message)
        else:
            response = search_activities(message)

        session.stream(response)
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
    title="Tours Recovery Provider",
    description="Tours and activities provider specialized in rebooking, cancellation, and replacement options after delays.",
)
add_compat_routes(app)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
