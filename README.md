# Guru Nanak HMS — Voice Agent

Python service that answers and places phone calls for the Guru Nanak Hospital Management System (Guru Nanak Hospital, Nairobi, Kenya). The agent introduces herself as **Vinita**:

- **Booking (inbound):** patient calls, then books, reschedules or cancels an appointment.
- **Survey (outbound):** after a visit, asks the patient how the service was, saves the answers, and escalates complaints and health concerns.

Vinita **owns the phone line**: she is a SIP extension on the hospital's Asterisk PBX (SIP over WSS, WebRTC media). She answers incoming calls herself, and the [backend](https://github.com/Guru-Nanak-Ngo/backend) asks her to place outbound calls (`POST /v1/calls`) and receives every call's outcome by webhook. Pipecat runs STT → LLM → TTS on the call audio.

> **Backend developers:** the integration contract is in [`docs/`](docs/README.md). Start with [architecture.md](docs/architecture.md), then [agent-api.md](docs/agent-api.md), [webhooks.md](docs/webhooks.md) and [backend-requirements.md](docs/backend-requirements.md).

## Stack

| Piece | Choice |
|---|---|
| Language | Python 3.11–3.13 |
| Voice pipeline | [Pipecat](https://github.com/pipecat-ai/pipecat) `1.17.0` + Pipecat Flows (`pipecat.flows`) |
| Telephony | Own SIP-over-WebSocket user agent (`telephony/ua.py`) + WebRTC media (aiortc via Pipecat `SmallWebRTCTransport`) on Asterisk |
| HTTP | FastAPI + uvicorn |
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

For real phone calls, set the `SIP_*` values in `.env` (extension, password, `SIP_WS_URL`). On start, Vinita registers with the PBX, and `GET /v1/health` shows `sip.registered`. No public URL or tunnel is needed: the agent connects *out* to the PBX.

## Live console

`http://localhost:8100/console` is a live view of Vinita. It's **off by default**: set `CONSOLE_ENABLED=true` in `.env`, then restart. It doesn't configure Vinita. It has two tabs: **Inbound** (patients calling Vinita) and **Outbound** (calls she places). Each tab has its own call list and a live-call badge. The Outbound tab's only action is **Call a patient** (phone number, survey or booking, optional language), which places a call through the PBX. It follows the live call automatically, and you can pick an earlier call from the list.

- **Vinita:** an avatar showing whether she is *listening*, *thinking* or *speaking*, plus the call (incoming or outgoing, number, timer).
- **Soundwaves:** live voice levels for Vinita and for the caller. They're measured per 80 ms of audio and replayed at real speed, so Vinita's wave matches what the caller hears.
- **Conversation:** the caller's transcription as they speak (interim words, then final sentences), and Vinita's replies word by word.
- **What Vinita is thinking:** her current goal in plain words (e.g. *Confirming who is calling*), each tool she uses with what she sent and what came back, every emergency-check verdict, transfers, and the outcome.

Sign in with `AGENT_API_KEY` from `.env`. The key is kept in that browser tab only. The console shows patient speech, so don't enable it on a server reachable by others unless access is restricted. To see it in action, call extension 100101. Automated tests can also start a browser-microphone call with `POST /v1/console/webrtc` (API key required).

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
│   │   └── routes.py             # /v1/health, POST /v1/calls, GET /v1/calls/{id}, …/hangup
│   ├── console/
│   │   ├── bus.py                # live event bus (transcripts, replies, tool calls, triage, outcomes)
│   │   ├── routes.py             # /console page, WS /v1/console/stream, POST /v1/console/webrtc (test calls)
│   │   └── index.html            # display-only live view: avatar, soundwaves, transcript, thinking
│   ├── telephony/
│   │   ├── sipmsg.py             # SIP messages + digest auth
│   │   ├── ua.py                 # SIP-over-WSS user agent: register, answer, dial, transfer (REFER), hang up
│   │   ├── media.py              # WebRTC answer → Pipecat SmallWebRTCTransport
│   │   ├── service.py            # CallManager: SIP call ↔ session ↔ conversation
│   │   └── phone.py              # Kenyan number normalisation
│   ├── sessions/
│   │   ├── models.py             # CreateSessionRequest, CallSession, enums
│   │   └── store.py              # in-memory call sessions, expiry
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
│   │   ├── bot.py                # per-call Pipecat pipeline (transport-agnostic)
│   │   ├── processors.py         # EmergencyTriage: LLM check on every patient sentence (async)
│   │   └── services.py           # ElevenLabs STT/TTS + LLM factory, per-language TTS model choice
│   └── safety/
│       └── triage.py             # Gemini emergency triage (structured output, medical safety settings)
├── tests/
│   ├── conftest.py
│   ├── unit/                     # API, SIP (fake Asterisk), call manager, webhooks, backend, flows, triage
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
