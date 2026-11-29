# Voice Agent API (called by the backend)

Status: **Draft** · Updated 2026-11-29 (the agent owns VoIP) · Implemented in `src/voice_agent/api/routes.py`

Vinita owns the hospital phone line: she is SIP extension `100101` on the Asterisk PBX. **Inbound calls need no API call.** She answers them herself and reports them with webhooks ([webhooks.md](webhooks.md)). The backend uses this API to **ask her to place a call**, for example a post-visit survey.

Base URL: `http://localhost:8100/v1` (local). Every endpoint except `/v1/health` requires:

```
Authorization: Bearer <AGENT_API_KEY>
Accept: application/json
Content-Type: application/json
X-Request-Id: <optional, echoed back>
```

Responses use the backend envelope: `{ "success", "message", "data", "meta", "errors" }`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/health` | Liveness, plus whether the phone line is registered (public) |
| POST | `/v1/calls` | Place an outbound call |
| GET | `/v1/calls/{session_id}` | Call status and outcome (inbound or outbound) |
| POST | `/v1/calls/{session_id}/hangup` | Ask Vinita to say goodbye and hang up |
| POST | `/v1/followups` | Send a discharge follow-up email + SMS. See [followups.md](followups.md) |

---

## GET `/v1/health`

```json
{
  "success": true, "message": "OK",
  "data": {
    "name": "Guru Nanak Voice Agent", "version": "v1", "active_sessions": 1, "backend_mode": "http",
    "sip": { "registered": true, "extension": "100101", "active_calls": 1, "last_error": null }
  },
  "meta": {}, "errors": null
}
```

Alert ops when `sip.registered` is false for more than a minute: Vinita can't take or make calls.

## POST `/v1/calls`

| Field | Type | Rules | Example |
|---|---|---|---|
| `purpose` | string | required, `survey` \| `booking` | `survey` |
| `patient_phone` | string | required, Kenyan mobile in any common format (`0712345678`, `254712345678`, `+254712345678`), the same rule as the backend's patients API | `0712000003` |
| `appointment_id` | string | ULID, **required when `purpose=survey`** | `01jdr1…` |
| `patient_id` | string \| null | patient ULID | `01jdq5…` |
| `language` | string \| null | `en` \| `sw`. **Send it when you know it**: Kiswahili auto-detection is weaker (research.md §4) | `sw` |
| `reference` | string \| null | ≤64. Your own id for this call (e.g. a survey-attempt id), echoed in every webhook | `srv-8812` |
| `context` | object | optional, ≤4 KB of hints, e.g. `{"patient_name":"Amina Wanjiku","doctor_name":"Dr. Asha Kaur"}` | |

```bash
curl -X POST http://localhost:8100/v1/calls \
  -H "Authorization: Bearer $AGENT_API_KEY" -H "Content-Type: application/json" -H "Accept: application/json" \
  -d '{"purpose":"survey","patient_phone":"0712000003","appointment_id":"01jdr1aaaaaaaaaaaaaaaaaaaa",
       "language":"sw","reference":"srv-8812","context":{"patient_name":"Amina Wanjiku"}}'
```

**201 Created**: Vinita starts dialling straight away.

```json
{
  "success": true, "message": "Calling.",
  "data": {
    "session_id": "vs_01jdr2x0e4f9g3h7j1k5m8n2p6", "reference": "srv-8812", "direction": "outbound",
    "purpose": "survey", "status": "pending", "outcome": null, "language": "sw",
    "created_at": "2026-11-29T10:00:00+00:00", "connected_at": null, "ended_at": null
  },
  "meta": {}, "errors": null
}
```

The result arrives as `session.started` (answered) and `session.ended` webhooks, with `outcome` `completed`, `no_answer`, `busy`, `declined`, `failed` and so on.

| Status | Cause |
|---|---|
| 401 | Missing or wrong `AGENT_API_KEY` |
| 422 | Validation, e.g. `errors.patient_phone: ["The patient_phone must be a valid Kenyan mobile number, e.g. 0712345678."]`, or `appointment_id` missing for a survey |
| 409 | Vinita is already on a call with this number. `data` is that call. Wait for its `session.ended` |
| 429 | Vinita is on `MAX_CONCURRENT_SESSIONS` calls. Retry later |
| 503 | The phone line isn't registered with the PBX right now. Retry later |

## GET `/v1/calls/{session_id}`

Returns the same object as above. `status`: `pending` (dialling or ringing) → `active` (in conversation) → `ended`. Ended calls are kept in memory for 24 h. Unknown id → `404`.

## POST `/v1/calls/{session_id}/hangup`

Body: `{ "reason": "…" }` (optional). Vinita says a short goodbye and hangs up. If the call is still ringing, she stops tracking it. **202** `"Hangup requested."` · **404** unknown · **409** already ended.
