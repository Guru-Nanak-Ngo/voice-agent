# Architecture

Status: **Draft** · Last checked against `backend@fa281a8`

## Responsibilities

| Concern | Backend (Laravel) | Voice agent (Python) |
|---|---|---|
| Kenyan (+254) phone numbers, provider account (Telnyx / Twilio recommended) | ✅ owns | — |
| Provider webhooks (incoming call, call status) | ✅ receives | — |
| Call records (`calls` table: direction, from/to, status, duration, recording) | ✅ owns | reports outcome via webhook |
| Deciding **when** to call (survey scheduling, retries, calling hours, consent) | ✅ owns | — |
| Telling the provider to dial / transfer / hang up | ✅ (provider REST API) | asks via webhook |
| Call audio (WebSocket media stream) | — | ✅ provider connects directly to agent |
| Speech-to-text, LLM, text-to-speech | — | ✅ |
| Conversation logic (booking, survey) | — | ✅ |
| Business rules (slot validity, double booking, permissions) | ✅ enforced on every REST call | never trusted locally |
| Data (patients, appointments, feedback) | ✅ source of truth | reads/writes via REST only |

The agent **stores no patient data**. A session holds context only in memory for the duration of the call, and the outcome goes back to the backend.

## Components

```
                 ┌──────────────────────── Backend (Laravel) ────────────────────────┐
  Patient phone  │  VoIP module                     HMS API (/api/v1)                 │
      │          │  - provider webhooks             - patients, doctors, slots        │
      │  PSTN    │  - calls table                   - appointments, feedback          │
      ▼          │  - survey scheduler (queue)      - audit logs                      │
┌─────────────┐  │  - /api/v1/voice/webhooks  ◄──────────────┐                        │
│  Telephony  │◄─┤    (receives agent events)                │                        │
│  provider   │  └──────┬──────────────────────────▲──────────┼────────────────────────┘
│ (Telnyx...) │         │ 1. POST /v1/sessions     │ REST     │ signed webhooks
└──────┬──────┘         ▼   (agent API key)        │ (Bearer, │ (HMAC)
       │          ┌─────────────────────────── Voice agent (Python, FastAPI + Pipecat) ─┐
       │  2. WSS  │  /v1/sessions   /v1/media/{session}   flows: booking, survey         │
       └─────────►│  STT (ElevenLabs) → LLM (Gemini) → TTS (ElevenLabs) + LLM triage     │
     audio stream └─────────────────────────────────────────────────────────────────────┘
```

## Inbound call (patient calls the hospital to book)

```
Patient      Provider            Backend                       Voice agent
  │  dials ──►│                     │                               │
  │           │── incoming webhook ─►│ create calls row             │
  │           │                     │ lookup caller by phone        │
  │           │                     │── POST /v1/sessions ─────────►│ purpose=booking
  │           │                     │◄─ 201 {session_id, stream_url}│
  │           │◄─ TwiML / XML / applet response with stream_url     │
  │           │──────── WebSocket media (wss://agent/v1/media/vs_…?token=…) ──►│
  │◄═══════════════════ conversation (audio both ways) ════════════════════════│
  │           │                     │◄── GET /patients?phone=… ─────│ (Bearer service token,
  │           │                     │◄── GET /doctors/{id}/slots ───│  X-Request-Id = session_id)
  │           │                     │◄── POST /appointments/holds ──│
  │           │                     │◄── POST /appointments ────────│
  │           │                     │◄── webhook session.ended ─────│ outcome, summary
  │           │◄─ hang up ──────────│ (or agent closes the stream)  │
```

The backend must answer the provider's incoming-call webhook quickly: Twilio, for example, times out after about 15 s. `POST /v1/sessions` returns in under 300 ms. It only reserves a session, and the AI pipeline starts when the media WebSocket connects.

## Outbound call (post-visit survey)

```
Backend scheduler (queue job)                 Provider              Voice agent
  │ appointment completed ≥ 24h ago, consent, calling hours, attempts < 3
  │── POST /v1/sessions purpose=survey, appointment_id ──────────────────────►│
  │◄─ 201 {session_id, stream_url} ───────────────────────────────────────────│
  │── provider "make call" API with stream_url ──►│── rings patient          │
  │                                               │── WebSocket media ───────►│
  │◄── POST /appointments/{id}/feedback ──────────────────────────────────────│
  │◄── webhook escalation.raised (low score / complaint / health concern) ────│
  │◄── webhook session.ended (outcome: completed | declined | no_answer …) ───│
```

If the patient doesn't answer, no WebSocket ever connects. The session expires after `connect_timeout_secs` (120 s default), and the agent sends `session.ended` with `outcome: "not_connected"`. The backend's own call-status webhook from the provider is the authority on no-answer and busy.

## Transfer to a human

The agent can't transfer the call itself, because the backend owns the call. It sends `transfer.requested` (see [webhooks.md](webhooks.md)). The backend calls the provider's transfer API (Twilio `<Dial>` update, Exotel connect applet, Plivo transfer), the media WebSocket closes, and the agent ends the session with `outcome: "transferred"`.

## Provider stream URLs

The `stream_url` returned by `POST /v1/sessions` goes into the provider's stream instruction:

| Provider | Kenya | Where it goes | Audio |
|---|---|---|---|
| **Telnyx** (recommended) | Kenyan DIDs on a SIP trunk, sold as "AI-ready" | `stream_url` with bidirectional streaming on call answer / dial | PCMU 8 kHz |
| **Twilio** | Kenyan local numbers (regulatory bundle required) | `<Connect><Stream url="{stream_url}"/></Connect>` | μ-law 8 kHz |
| Plivo / Exotel | India-focused; supported by the code but not recommended for Kenya | Plivo `<Stream bidirectional="true">`, Exotel Voicebot applet | 8 kHz |

**Africa's Talking** is the most common Kenyan voice API, but its voice product is XML-driven (`<Say>`, `<Play>`, `<Dial>`) and we found no raw-audio WebSocket stream. Using it would mean SIP into a SIP-to-WebSocket gateway such as jambonz (Pipecat has a jambonz serializer). That isn't built yet. Confirm with Africa's Talking before choosing it.

The agent detects the provider from the first WebSocket message (Pipecat `parse_telephony_websocket`). `provider` in the session request must match the detected provider, or the agent closes the socket.

## Environments

| Env | Agent URL | Backend URL |
|---|---|---|
| local | `http://localhost:8100` (expose with a tunnel such as ngrok for provider WebSockets) | `http://localhost:8000` |
| production | TBD | `https://nanak-api.techlup.co.ke` |

The agent's `PUBLIC_WS_BASE_URL` must be reachable by the provider (`wss://`). The backend's `/api/v1/voice/webhooks` must be reachable by the agent.

## Security summary

| Direction | Mechanism |
|---|---|
| Backend → agent HTTP | `Authorization: Bearer <AGENT_API_KEY>` (shared secret, rotated by env) |
| Provider → agent WebSocket | One-time `token` query parameter, bound to the session, valid until the session connects or expires |
| Agent → backend REST | Sanctum token of a service user with role `voice_agent` |
| Agent → backend webhooks | `X-Voice-Signature` HMAC-SHA256 with `VOICE_WEBHOOK_SECRET`, plus timestamp replay window |

Privacy (Kenya Data Protection Act 2019, see research.md §5): health data is *sensitive personal data*. The agent states at the start of every call that it is an AI assistant. It never logs raw transcripts with phone numbers or names unredacted, and it sends recordings and transcripts only to the backend. Call audio is processed by ElevenLabs (STT/TTS), and transcripts by Google Gemini (conversation and emergency triage). Their data processing terms and region (ElevenLabs offers data-residency and zero-retention options) need to be confirmed. Sending sensitive data abroad (ElevenLabs and LLM servers are outside Kenya) needs a lawful basis under the DPA's cross-border rules, and may need explicit consent and ODPC approval.
