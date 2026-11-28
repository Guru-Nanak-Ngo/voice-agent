# Guru Nanak HMS — Voice Agent

Python service that answers and places phone calls for the Guru Nanak Hospital Management System (Guru Nanak Hospital, Nairobi, Kenya). The agent introduces herself as **Vinita**:

- **Booking (inbound):** patient calls, then books, reschedules or cancels an appointment.
- **Survey (outbound):** after a visit, asks the patient how the service was, saves the answers, and escalates complaints and health concerns.

It is a service **used by the [backend](https://github.com/Guru-Nanak-Ngo/backend)**. The backend owns VoIP (numbers, provider, dialing, transfers) and asks this service to run the conversation. Telephony audio reaches us as a provider media-stream WebSocket (Telnyx / Twilio recommended for Kenya; Plivo / Exotel also supported), and Pipecat runs STT → LLM → TTS.

> **Backend developers:** the integration contract is in [`docs/`](docs/README.md). Start with [architecture.md](docs/architecture.md), then [agent-api.md](docs/agent-api.md), [webhooks.md](docs/webhooks.md) and [backend-requirements.md](docs/backend-requirements.md).

## Stack

| Piece | Choice |
|---|---|
| Language | Python 3.11–3.13 |
| Voice pipeline | [Pipecat](https://github.com/pipecat-ai/pipecat) `1.17.0` + Pipecat Flows (`pipecat.flows`) |
| HTTP / WebSocket | FastAPI + uvicorn |
| STT | ElevenLabs Scribe v2 Realtime (`scribe_v2_realtime`): English, Kiswahili |
| TTS | ElevenLabs `eleven_v4_turbo` (English, Kiswahili) via Text-to-Dialogue WebSocket. `eleven_flash_v2_5` optional, English only |
| LLM | Google Gemini `gemini-3.5-flash-lite` for now (conversation + emergency triage); `gemini-3.8-flash` once billing is on |
| VAD | Silero |

## Quick start

```bash
python3.11 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cp .env.example .env          # set AGENT_API_KEY, VOICE_WEBHOOK_SECRET; ELEVENLABS_API_KEY + GOOGLE_API_KEY for real calls
.venv/bin/voice-agent         # http://localhost:8100/v1/health  ·  API docs: /v1/docs
.venv/bin/pytest              # unit + flow tests, no network needed
GOOGLE_API_KEY=... .venv/bin/pytest tests/evals -v   # live emergency-triage evaluation (costs a few API calls)
.venv/bin/ruff check src tests
```

`BACKEND_MODE=mock` (the default) uses an in-memory HMS with demo data, because the backend has no appointment endpoints yet. The demo caller is `+254712000003` (Amina Wanjiku, DOB 1985-04-12), and the demo survey appointment is `01jdr1aaaaaaaaaaaaaaaaaaaa`. Set `BACKEND_MODE=http` with `BACKEND_URL` (production: `https://nanak-api.techlup.co.ke`) and `BACKEND_TOKEN` to use the real backend.

For real phone calls, the provider must reach `PUBLIC_WS_BASE_URL` over `wss://`. Locally, run a tunnel, for example `ngrok http 8100`.

## Project structure

```
voice-agent/
├── docs/                         # contract shared with the backend team (read first)
│   ├── README.md                 # index + conventions
│   ├── architecture.md           # responsibilities, inbound/outbound sequences
│   ├── agent-api.md              # API this service exposes
│   ├── webhooks.md               # events we send to the backend (HMAC-signed)
│   ├── backend-requirements.md   # endpoints/role we need from the backend
│   ├── call-flows.md             # booking + survey scripts
│   └── research.md               # background research & decisions
├── src/voice_agent/
│   ├── main.py                   # FastAPI app factory, lifespan, session sweeper, entrypoint
│   ├── config.py                 # pydantic-settings (.env)
│   ├── ids.py                    # lowercase ULIDs, vs_/evt_ ids
│   ├── api/
│   │   ├── envelope.py           # backend-style envelope, errors, X-Request-Id
│   │   └── routes.py             # /v1/health, /v1/sessions, WS /v1/media/{id}
│   ├── sessions/
│   │   ├── models.py             # CreateSessionRequest, CallSession, enums
│   │   └── store.py              # in-memory store, one-time media tokens, expiry
│   ├── backend/
│   │   ├── client.py             # HmsBackend protocol + HttpBackend (real API)
│   │   ├── models.py             # Patient, Doctor, Slot, Hold, Appointment, Feedback
│   │   └── mock.py               # in-memory HMS until backend endpoints exist
│   ├── events/
│   │   └── webhooks.py           # signed webhook sender + verify()
│   ├── flows/                    # Pipecat Flows conversation graphs
│   │   ├── context.py            # per-call state
│   │   ├── common.py             # system prompt, transfer, emergency, end
│   │   ├── booking.py            # verify/register → intent → doctor → slots → hold → confirm
│   │   ├── survey.py             # consent → ratings → comment → health → save → escalate
│   │   └── timefmt.py            # spoken times: English, and Kiswahili on the Swahili clock
│   ├── pipeline/
│   │   ├── bot.py                # per-call Pipecat pipeline, provider serializers
│   │   ├── processors.py         # EmergencyTriage: LLM check on every patient sentence (async)
│   │   └── services.py           # ElevenLabs STT/TTS + LLM factory, per-language TTS model choice
│   └── safety/
│       └── triage.py             # Gemini emergency triage (structured output, medical safety settings)
├── tests/
│   ├── conftest.py
│   ├── unit/                     # API, webhooks, backend client/mock, flows, triage, services
│   └── evals/                    # live Gemini triage cases (English/Kiswahili), need GOOGLE_API_KEY
├── Dockerfile
├── .github/workflows/ci.yml
├── .env.example
└── pyproject.toml
```

## Working agreement

1. Before working: pull `Guru-Nanak-Ngo/backend` and read `backend/docs/`. Its conventions (envelope, ULIDs, `X-Request-Id`) are ours too.
2. Contract change → update `docs/` in the same PR. The backend team reads it.
3. The agent never stores patient data. The backend is the source of truth.
