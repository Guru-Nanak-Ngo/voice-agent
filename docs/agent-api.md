# Voice Agent API (called by the backend)

Status: **Draft** · Implemented in `src/voice_agent/api/`

Base URL: `http://localhost:8100/v1` (local). Every HTTP endpoint except `/v1/health` requires:

```
Authorization: Bearer <AGENT_API_KEY>
Accept: application/json
Content-Type: application/json
X-Request-Id: <optional, echoed back>
```

Responses use the backend envelope:

```json
{ "success": true, "message": "OK", "data": {}, "meta": {}, "errors": null }
```

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/health` | Liveness and dependency check (public) |
| POST | `/v1/sessions` | Reserve a conversation session for a call and get the stream URL |
| GET | `/v1/sessions/{session_id}` | Session status and outcome |
| POST | `/v1/sessions/{session_id}/hangup` | Ask the agent to say goodbye and end |
| WS | `/v1/media/{session_id}?token=…` | **Provider** connects here with call audio. Not for the backend |

---

## GET `/v1/health`

```json
{
  "success": true,
  "message": "OK",
  "data": { "name": "Guru Nanak Voice Agent", "version": "v1", "active_sessions": 3, "backend_mode": "http" },
  "meta": {}, "errors": null
}
```

## POST `/v1/sessions`

Call this from the provider's incoming-call webhook (inbound), or right before asking the provider to dial (outbound).

| Field | Type | Rules | Example |
|---|---|---|---|
| `purpose` | string | required, `booking` \| `survey` | `booking` |
| `direction` | string | required, `inbound` \| `outbound` | `inbound` |
| `provider` | string | required, `telnyx` \| `twilio` \| `plivo` \| `exotel` | `telnyx` |
| `call_id` | string | required. The backend's `calls` row ULID. Echoed in every webhook | `01jdr0b7c9k2m4n6p8q0s2t4v6` |
| `patient_phone` | string | required, E.164 | `+254712000003` |
| `patient_id` | string \| null | ULID if the backend already matched the caller | `01jdq5w8m3x1y7z2k9p4r6t0vb` |
| `appointment_id` | string \| null | **required when `purpose=survey`** | `01jdr…` |
| `language` | string \| null | `en` \| `sw` (Kiswahili). `null` lets the agent ask and detect the language | `sw` |
| `context` | object | optional, ≤ 4 KB. Extra hints, e.g. `{"patient_name":"Amina Wanjiku","doctor_name":"Dr. Asha Kaur","visit_date":"2026-11-27"}` | |

```bash
curl -X POST http://localhost:8100/v1/sessions \
  -H "Authorization: Bearer $AGENT_API_KEY" -H "Content-Type: application/json" -H "Accept: application/json" \
  -d '{"purpose":"survey","direction":"outbound","provider":"telnyx","call_id":"01jdr0b7c9k2m4n6p8q0s2t4v6",
       "patient_phone":"+254712000003","patient_id":"01jdq5w8m3x1y7z2k9p4r6t0vb",
       "appointment_id":"01jdr1aaaaaaaaaaaaaaaaaaaa","language":"sw",
       "context":{"patient_name":"Amina Wanjiku","doctor_name":"Dr. Asha Kaur","visit_date":"2026-11-27"}}'
```

**201 Created**

```json
{
  "success": true,
  "message": "Session created.",
  "data": {
    "session_id": "vs_01jdr2x0e4f9g3h7j1k5m8n2p6",
    "status": "pending",
    "stream_url": "wss://agent.example.com/v1/media/vs_01jdr2x0e4f9g3h7j1k5m8n2p6?token=Zk3…",
    "expires_at": "2026-11-28T20:02:00+00:00"
  },
  "meta": {}, "errors": null
}
```

Give `stream_url` to the provider unchanged. The token is single-use and expires at `expires_at` (120 s, set by `SESSION_CONNECT_TIMEOUT_SECS`).

| Status | Cause |
|---|---|
| 401 | Missing / wrong `AGENT_API_KEY` |
| 422 | Validation, e.g. `errors.appointment_id: ["The appointment_id field is required when purpose is survey."]` |
| 429 | Agent at capacity (`MAX_CONCURRENT_SESSIONS`). Backend should play a fallback message or route to reception |

## GET `/v1/sessions/{session_id}`

```json
{
  "success": true,
  "message": "OK",
  "data": {
    "session_id": "vs_01jdr2…",
    "call_id": "01jdr0b7…",
    "purpose": "survey",
    "status": "ended",
    "outcome": "completed",
    "language": "sw",
    "created_at": "2026-11-28T20:00:00+00:00",
    "connected_at": "2026-11-28T20:00:09+00:00",
    "ended_at": "2026-11-28T20:02:41+00:00"
  },
  "meta": {}, "errors": null
}
```

`status`: `pending` (waiting for provider WebSocket) → `active` → `ended`.
`outcome` (when ended): see [webhooks.md → session.ended](webhooks.md#sessionended).

Sessions are kept in memory for 24 h after they end, then forgotten. Unknown id → `404`.

## POST `/v1/sessions/{session_id}/hangup`

Use it when the backend needs to end the conversation, for example an admin cancels a survey campaign or the provider reports the patient hung up. The agent says a short goodbye if the call is still connected, closes the stream, and sends `session.ended`.

| Field | Type | Rules |
|---|---|---|
| `reason` | string | optional, ≤ 200 |

**202 Accepted**: `message: "Hangup requested."` · **404** unknown session · **409** session already ended.

## WS `/v1/media/{session_id}?token=…` (provider only)

The provider's media-stream WebSocket (Telnyx media streaming, Twilio Media Streams, Plivo Audio Stream, Exotel Voicebot). The backend never calls this directly. It only hands the URL to the provider.

- Wrong or expired token, unknown session, or a detected provider that differs from the session's `provider` → socket closed with code `4401` / `4404` / `4409`.
- The agent runs one Pipecat pipeline per connection: provider serializer → VAD → STT → LLM (Pipecat Flows) → TTS → provider serializer.
