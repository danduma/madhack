# Missed-Connection Rescue Agent

## Summary

Build a two-agent travel recovery system on the Orca boilerplate:

- The **consumer agent** is a disruption coordinator that detects broken travel plans, queries available provider agents through Orca, compares rescue options, and asks the user to approve paid changes.
- The **provider agent** implemented by this repo will be a **Tours/Activities provider** specialized in late rebooking, cancellation, and replacement activities after delays or missed connections.
- The MVP demo shows a traveler reporting a delay, the consumer contacting multiple providers, and the system returning two ranked rescue plans plus an approval step before confirmation.

Primary demo prompt:

> “My train to Madrid is delayed by 3 hours. I’ll miss my 20:30 walking tour and probably dinner. Please fix tonight, keep extra cost under 80 EUR, and avoid changing my hotel.”

Success means the system:
- identifies the disruption and impacted itinerary items
- queries at least 2 provider agents, including this repo’s tours provider
- returns 2 recovery options with timing/cost tradeoffs
- requires explicit approval before any booking/cancellation
- confirms a revised itinerary in a calm, concise format

## Key Changes

### Product behavior

Implement the product as a **travel disruption recovery assistant**, not a general trip planner.

The consumer must:
- classify the user request as a disruption/recovery flow
- extract a structured recovery request from free text
- infer impacted bookings from current turn plus recent chat history
- discover connected providers via `session.available_agents`
- ask relevant agents only, using focused task prompts
- normalize provider responses into a common internal shape
- generate exactly **2 rescue plans**:
  - `lowest_extra_cost`
  - `best_experience_under_budget`
- ask the user to approve one option before any paid action
- support a follow-up command like `approve option A`

The provider must:
- act as a **Tours/Activities service specialist**
- support search, book, cancel, and reschedule flows
- prefer late-evening or next-morning replacement activities when the original plan is missed
- return structured, compact responses designed for consumer reasoning rather than end-user prose

### Consumer implementation

`consumer/main.py` should be planned around four behaviors:

1. **Intent extraction**
- Parse these fields from the user message when present:
  - `disruption_type`
  - `new_arrival_time`
  - `city`
  - `date`
  - `budget_extra_eur`
  - `must_keep`
  - `must_not_change`
  - `affected_bookings`
- Use simple heuristics first for times, budget, and obvious phrases like `delayed`, `missed`, `cancelled`, `under X euros`.
- Use the LLM only to fill gaps or summarize ambiguous constraints.

2. **Itinerary state model**
- Build a lightweight in-memory itinerary object from recent chat history using `ChatHistoryHelper`.
- Internal shape:

```json
{
  "city": "Madrid",
  "date": "2026-03-21",
  "new_arrival_time": "21:15",
  "budget_extra_eur": 80,
  "constraints": {
    "avoid_hotel_change": true,
    "must_keep": [],
    "approval_required_over_eur": 0
  },
  "bookings": [
    {
      "booking_id": "tour_abc",
      "provider_type": "tour",
      "name": "Old Town Night Walk",
      "time": "20:30",
      "status": "missed"
    }
  ]
}
```

3. **Provider orchestration**
- Query provider agents by capability, not by hardcoded team names.
- Use `session.available_agents` descriptions/slugs to detect likely domains:
  - tours/activity
  - restaurant
  - hotel
  - transport/transfer
- Send narrow prompts that request structured output.
- If a provider is unavailable, continue gracefully and note that the plan is partial.

4. **Plan synthesis and approval**
- Normalize all provider results into a common candidate-option structure.
- Score candidate plans with a fixed formula:

`score = preserved_bookings * 30 - extra_cost_eur * 0.5 - added_wait_minutes * 0.2 - changed_items * 10`

- Return the top 2 options only.
- Do not auto-confirm any action that changes or adds cost.
- When the user approves, execute the required booking/cancel/reschedule calls and send a final revised itinerary.

### Provider implementation

`provider/main.py` should represent a **Tours/Activities provider** with these supported actions:

- `search_activities`
- `check_availability`
- `book_activity`
- `cancel_booking`
- `reschedule_booking`

The provider should expose or emulate these data fields in every relevant result:
- `id`
- `name`
- `city`
- `start_time`
- `duration_minutes`
- `price_eur`
- `location`
- `cancellable`
- `reschedulable`
- `booking_status`
- `notes`

Use a mock in-memory catalog if no assigned API is ready. The catalog should include:
- 6-10 activities
- a mix of evening and next-morning options
- varied prices and durations
- at least 2 alternatives suitable after late arrival
- at least 1 booking that can be rescheduled
- at least 1 booking that must be canceled instead

Provider response contract should be stable and compact. Required response shape:

```json
{
  "status": "success",
  "action": "search_activities",
  "summary": "Found 2 activities after 21:30 under 30 EUR.",
  "results": [
    {
      "id": "act_203",
      "name": "Late Tapas Crawl",
      "start_time": "21:45",
      "duration_minutes": 90,
      "price_eur": 28,
      "location": "Plaza Mayor",
      "cancellable": true,
      "reschedulable": false,
      "notes": "Good fit for late arrival"
    }
  ]
}
```

If no option exists, respond with:
- `status: "no_match"`
- empty `results`
- a `summary` that states why

### Consumer-to-provider prompting contract

All provider queries should request the same structured format and be phrased narrowly.

Example queries:
- “A traveler will arrive in Madrid at 21:15 instead of 18:00. Their 20:30 activity is missed. Find replacement activities after 21:30 today under 30 EUR. Return JSON-like fields: id, name, start_time, duration_minutes, price_eur, location, cancellable, reschedulable, notes.”
- “Booking `tour_abc` can no longer be attended because of a train delay. Can it be rescheduled after 21:30 today or tomorrow morning? Return status, options, fees, and summary.”
- “Cancel booking `tour_abc`. Return cancellation status, refund amount, and confirmation ID.”

### User-facing response format

Consumer responses should always use this format:

1. `What changed`
2. `What I checked`
3. `Option A`
4. `Option B`
5. `Recommendation`
6. `Approval prompt`

Example style:

- What changed: Your delayed arrival means the 20:30 walking tour is no longer feasible.
- What I checked: tour alternatives, dinner timing, and hotel late-arrival risk.
- Option A: cancel the tour and replace it with a 21:45 tapas crawl. Extra cost: 22 EUR.
- Option B: move the activity to tomorrow morning and keep tonight unbooked. Extra cost: 8 EUR.
- Recommendation: Option A preserves the evening experience and stays within budget.
- Reply with `approve option A` or `approve option B`.

### Demo scenario and script

Use a fixed demo story to reduce variance:

Initial itinerary:
- arrive Madrid at 18:00
- dinner at 19:00
- walking tour at 20:30
- hotel check-in by 22:00

Disruption:
- train delayed; new arrival 21:15

Required consumer behavior:
- identify dinner and walking tour as at risk/missed
- ask tours provider for same-night and next-morning alternatives
- ask restaurant provider if dinner can be moved or replaced
- optionally ask hotel provider if late check-in is acceptable
- present 2 rescue options with explicit extra cost

Final live demo sequence:
- show the original plan
- enter the disruption prompt
- show consumer “checking providers”
- stream short provider interactions
- show 2 options
- approve one option
- show revised itinerary and confirmations

## Test Plan

### Core consumer scenarios

1. **Delay with budget**
- Input: delayed arrival, one missed activity, budget cap
- Expect: 2 rescue options, both within budget if possible, approval required

2. **Provider partially unavailable**
- One provider is missing or unreachable
- Expect: consumer still produces a partial recovery plan and states the missing service

3. **No same-night activity available**
- Expect: Option A becomes next-morning reschedule, Option B becomes cancellation plus free evening recommendation

4. **Approval flow**
- Input: `approve option A`
- Expect: consumer executes only the selected actions and returns final confirmation

5. **Ambiguous user message**
- Message lacks budget or city
- Expect: consumer infers from history if possible; otherwise asks one direct clarification

### Provider scenarios

1. `search_activities` finds late-night matches
2. `search_activities` returns `no_match` when no valid results exist
3. `reschedule_booking` succeeds when a compatible slot exists
4. `reschedule_booking` falls back to cancel + suggest alternatives when not possible
5. `cancel_booking` returns confirmation and fee/refund data
6. `book_activity` returns a stable booking confirmation object

### Acceptance criteria

The feature is ready when:
- both agents run in the current boilerplate without changing the app structure
- the consumer can call this repo’s provider via Orca
- the provider consistently returns structured responses
- the consumer generates two ranked rescue plans from provider data
- the approval round-trip works end to end
- the demo story can be run reliably in under 2 minutes

## Assumptions and Defaults

- The implementation assumes this repo’s provider agent will be **Tours/Activities**, because it gives the cleanest disrupted-travel demo and the strongest reschedule/cancel story.
- If a real travel API is not ready, the provider will use a mock in-memory dataset for the hackathon MVP.
- The consumer will rely on simple extraction heuristics first and use an LLM only for ambiguity handling and polished summaries.
- Provider discovery is based on connected agent metadata (`slug`, `name`, `description`) rather than hardcoded team IDs.
- All paid or state-changing actions require explicit user approval before execution.
- The plan targets an MVP optimized for live demo reliability, not a production-grade booking engine.
