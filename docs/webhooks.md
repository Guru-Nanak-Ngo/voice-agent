# Webhooks: voice agent → backend

Status: **Draft** · Updated 2026-11-29 (the agent owns VoIP) · Signer: `src/voice_agent/events/webhooks.py`

The agent sends these for **every** call, inbound or outbound. Inbound calls exist on the backend only through these webhooks, so store them as your call log.

The agent reports **call lifecycle and control** events to the backend. **Data writes** (bookings, survey answers) go through the normal REST API instead (see [backend-requirements.md](backend-requirements.md)), so they get the backend's validation, permissions and audit log. Webhooks never carry a booking that the backend has not already confirmed over REST.

## Endpoint the backend must expose

```
POST {BACKEND_URL}/api/v1/voice/webhooks
```

- Public route (no Sanctum token), **authenticated by signature**.
- Respond `2xx` within 5 s. Do slow work in a queued job.
- The agent retries `5xx`, `408`, `429` responses and network errors 3 times, with backoff of 1 s, 5 s and 25 s. Other `4xx` responses are final (for example `409` on `transfer.requested`, or `401` for a bad signature). Make handling **idempotent** by `event_id`.

## Headers

| Header | Example | Purpose |
|---|---|---|
| `Content-Type` | `application/json` | |
| `X-Voice-Event` | `session.ended` | Event type (also in body) |
| `X-Voice-Event-Id` | `evt_01jdr3…` | Unique per event. Dedupe on it |
| `X-Voice-Timestamp` | `1764360161` | Unix seconds when signed |
| `X-Voice-Signature` | `sha256=5f2b…` | HMAC-SHA256, hex |
| `X-Request-Id` | `vs_01jdr2…` | The session id. Matches the agent's REST calls in audit logs |

### Verifying the signature (Laravel)

```
signed_payload = X-Voice-Timestamp + "." + raw_request_body
expected       = "sha256=" + hex(hmac_sha256(VOICE_WEBHOOK_SECRET, signed_payload))
```

Reject when the signature doesn't match (`hash_equals`), or when the timestamp is more than 300 s from now (replay protection).

```php
$ts   = $request->header('X-Voice-Timestamp');
$sig  = $request->header('X-Voice-Signature');
$calc = 'sha256='.hash_hmac('sha256', $ts.'.'.$request->getContent(), config('services.voice_agent.webhook_secret'));

abort_unless($ts && abs(time() - (int) $ts) <= 300 && hash_equals($calc, (string) $sig), 401);
```

## Body envelope

```json
{
  "event_id": "evt_01jdr3…",
  "event": "session.ended",
  "occurred_at": "2026-11-28T20:02:41+00:00",
  "session_id": "vs_01jdr2…",
  "reference": "srv-8812",
  "direction": "outbound",
  "data": { }
}
```

## Events

| Event | When | Backend should |
|---|---|---|
| `session.started` | The call was answered (Vinita picked up an inbound call, or the patient answered hers) | Create or mark the call record `in_progress` |
| `session.ended` | Call over for any reason, including never answered | Store outcome, summary, duration. For surveys, schedule a retry on `no_answer` / `busy` |
| `transfer.requested` | Caller asked for a human, or an emergency was detected | **Informational**: Vinita performs the transfer herself (SIP REFER). Alert staff for emergencies |
| `escalation.raised` | Low survey score, complaint, or health concern; no live transfer needed | Create a follow-up task / notify hospital admin |

### `session.started`

```json
"data": { "purpose": "booking", "direction": "inbound", "caller_id": "0712000003", "patient_phone": "+254712000003", "language": "sw" }
```

### `session.ended`

```json
"data": {
  "outcome": "completed",
  "duration_secs": 152,
  "language": "sw",
  "patient_id": "01jdq5…",
  "appointment_ids": ["01jdr5…"],
  "feedback_id": null,
  "survey": null,
  "summary": "Booked follow-up with Dr. Asha Kaur on 2 Dec 10:30 EAT.",
  "transcript": [
    { "role": "agent", "text": "Namaste, I'm Vinita, Guru Nanak Hospital's automated assistant…", "at": "2026-11-28T20:00:10+00:00" },
    { "role": "patient", "text": "…", "at": "…" }
  ]
}
```

| `outcome` | Meaning |
|---|---|
| `completed` | Goal achieved (booked / rescheduled / cancelled / survey answered) |
| `no_action` | Caller only asked a question, or didn't proceed |
| `declined` | Patient declined the survey, rejected the call (603), or opted out of AI calls |
| `transferred` | Handed to a staff extension by SIP transfer (`transfer.requested` was sent before) |
| `caller_hung_up` | Patient disconnected mid-conversation |
| `no_answer` | Outbound: the patient didn't answer (480/408/487) |
| `busy` | Outbound: the line was busy (486/600) |
| `not_connected` | The call never got as far as a conversation within the connect timeout |
| `failed` | Agent error (STT/LLM/backend unavailable). The caller was told to call back |

`survey` holds the post-visit survey answers when the call was a survey (`overall_rating`, `doctor_rating`, `wait_time_rating`, `cleanliness_rating`, `comment`, `health_concern`, `language`, `call_id`). Store them on the appointment: it's how they reach the backend until `POST /appointments/{id}/feedback` exists.

`transcript` is included only when `SEND_TRANSCRIPTS=true`. Phone numbers and other identifiers spoken by the patient are masked. Store it only if the patient consented (see research.md §5).

### `transfer.requested`

```json
"data": {
  "target": "reception",
  "reason": "emergency",
  "note": "cardiac: Caller reports ongoing chest pain and sweating for an hour.",
  "extension": "2999"
}
```

`target`: `reception` \| `emergency_desk` \| `nurse`. `extension` is the PBX extension Vinita is transferring to, or `null` when that target isn't configured: then she gives guidance (999/112, hospital number) instead of transferring.
`reason`: `caller_request` \| `emergency` \| `agent_unable` \| `complaint`.
Respond **200**. The response does not affect the transfer. For `reason: emergency`, alert the emergency desk or on-call staff in the backend as well.

### `escalation.raised`

```json
"data": {
  "type": "low_rating",
  "severity": "medium",
  "appointment_id": "01jdr1…",
  "feedback_id": "01jdr6…",
  "note": "Rated 1/5. Waited 3 hours, rude at billing counter."
}
```

`type`: `low_rating` \| `complaint` \| `health_concern` \| `callback_requested` \| `wrong_number` (the person who answered a survey call says the patient doesn't use this number: check the patient's phone).
`severity`: `low` \| `medium` \| `high`. `health_concern` is always `high`.
