# Architecture

Status: **Draft** · Updated 2026-11-29: **the voice agent owns VoIP** · Checked against `backend@dd3c4fd`

## Responsibilities

| Concern | Voice agent (Python) | Backend (Laravel) |
|---|---|---|
| Phone line: SIP extension on the hospital's Asterisk PBX | ✅ registers and keeps it registered | — |
| Answering patient calls (inbound) | ✅ answers, identifies the caller by caller ID | — |
| Placing calls (outbound, e.g. surveys) | ✅ dials through the PBX | ✅ decides **who** and **when**, then calls `POST /v1/calls` |
| Call audio (WebRTC: DTLS-SRTP, ICE), STT, LLM, TTS, conversation | ✅ | — |
| Transfers to staff (reception, emergency desk) | ✅ SIP blind transfer (REFER) to an extension | — |
| Call records and outcomes | reports them with webhooks | ✅ stores them (`POST /api/v1/voice/webhooks`) |
| Patients, appointments, availability, feedback (source of truth) | reads/writes through the REST API only | ✅ enforces every rule |
| Survey scheduling (24–72 h after a completed visit, consent, calling hours, retries) | — | ✅ |

The agent **stores no patient data**. A call session lives in memory for the length of the call, and the outcome goes to the backend.

## Components

```
   Patient phone ──PSTN/SIP trunk──► Asterisk PBX (api.techlup.co.ke)
                                          │  SIP over WSS  (wss://…:8089/ws), extension 100101
                                          │  WebRTC media  (DTLS-SRTP + ICE, Opus/PCMU)
                                          ▼
   ┌──────────────────────── Voice agent (Python: FastAPI + Pipecat) ────────────────────────┐
   │ telephony/ua.py    SIP user agent: REGISTER, INVITE/ACK/BYE/CANCEL, REFER, OPTIONS      │
   │ telephony/media.py WebRTC answer (aiortc) → Pipecat SmallWebRTCTransport                │
   │ telephony/service  CallManager: call ↔ session ↔ conversation, transfers, hang-up       │
   │ pipeline/bot.py    STT (ElevenLabs) → emergency triage (Gemini) → LLM (Gemini) → TTS     │
   │ api/routes.py      /v1/health, POST /v1/calls, GET /v1/calls/{id}, …/hangup              │
   └───────────────┬───────────────────────────────────────────────▲──────────────────────────┘
       REST (Bearer service token, X-Request-Id = session id)      │  POST /v1/calls (Bearer AGENT_API_KEY)
       signed webhooks (HMAC) ─────────────────────────┐            │
                                                        ▼            │
                                    ┌──────────── Backend (Laravel HMS) ───────────┐
                                    │ patients, availability, appointments, fees    │
                                    │ /api/v1/voice/webhooks, survey scheduler      │
                                    └───────────────────────────────────────────────┘
```

## Inbound call (patient calls the hospital to book)

```
Patient → PBX       PBX → Vinita (SIP/WSS)              Vinita → Backend
  dials  ─────────► INVITE (SDP offer)
                    ◄── 100 Trying, 180 Ringing
                    ◄── 200 OK (SDP answer)  ──────────► webhook session.started (caller_id, patient_phone)
                    ─── ACK
  ◄══════════ conversation (WebRTC audio) ══════════►  GET /patients?q=…, GET /availability, POST /appointments …
                    ◄── BYE (Vinita ends)  or  BYE ──►  webhook session.ended (outcome, summary)
```

Caller ID (for example `0712000003`) is normalised to `+254712000003` and used to look the patient up. A caller ID that isn't a Kenyan mobile, such as an internal extension, starts the call without a known patient.

## Outbound call (post-visit survey)

```
Backend scheduler                         Vinita                                PBX / patient
  POST /v1/calls {purpose: survey, …} ──► 201 {session_id, status: pending}
                                          INVITE sip:0712000003@pbx (no SDP) ─► rings the patient
                                          ◄── 200 OK (SDP offer)
                                          ACK (SDP answer) ───────────────────►
                                          webhook session.started ───► backend
                                          ◄════════ survey conversation ═══════►
                                          POST /appointments/{id}/feedback ──► backend
                                          BYE ─────────────────────────────────►
                                          webhook session.ended (completed | no_answer | busy | declined …)
```

Outgoing INVITEs use a *late offer*: Asterisk sends the SDP offer in its 200 OK and Vinita answers in the ACK. The dial string is configurable (`SIP_DIAL_FORMAT`: `{local}` → `0712000003`, `{msisdn}` → `254712000003`, `{number}` → `+254712000003`) to match the PBX dialplan.

## Transfer to a human

When the caller asks for a person, or an emergency is detected, Vinita finishes speaking first, for example the 999/112 guidance. Then she sends a **SIP REFER** (blind transfer) to the configured extension (`SIP_TRANSFER_RECEPTION`, `SIP_TRANSFER_EMERGENCY`, `SIP_TRANSFER_NURSE`). Asterisk connects the caller and ends Vinita's leg. The backend is told with the `transfer.requested` webhook (informational). If no extension is configured, Vinita gives guidance only.

## PBX requirements (Asterisk)

| Item | Value / note |
|---|---|
| Endpoint | `100101` (PJSIP), `webrtc=yes` (DTLS-SRTP, ICE, AVPF, rtcp-mux), transport `transport-wss` |
| WebSocket | `wss://api.techlup.co.ke:8089/ws` (Asterisk HTTP server, `res_http_websocket`) |
| Codecs | Opus preferred, PCMU/PCMA fine. The agent resamples to 16 kHz |
| Dialplan | Calls to `100101` reach Vinita. Calls **from** `100101` can dial Kenyan mobiles (format = `SIP_DIAL_FORMAT`) and the transfer extensions |
| Caller ID | Outbound calls should present the hospital's number, not the extension's display name |
| Verified | 2026-11-29: REGISTER with digest auth → 200 OK (Asterisk 22.5.2), with a refresh every ~4 min. Live inbound call: the PBX offered PCMU/8000, Vinita answered in 0.11 s, the conversation started in 0.38 s, and she understood the caller. Asterisk's audio switches from 48 kHz stereo to 8 kHz mono at call start, which the agent's adaptive resampler handles |

## Security summary

| Direction | Mechanism |
|---|---|
| Backend → agent HTTP | `Authorization: Bearer <AGENT_API_KEY>` (shared secret) |
| Agent ↔ PBX | SIP over **WSS** (TLS) with digest auth. Media is **DTLS-SRTP**. Credentials live only in the agent's `.env` |
| Agent → backend REST | Sanctum token of a service user with role `voice_agent` |
| Agent → backend webhooks | `X-Voice-Signature` HMAC-SHA256 with `VOICE_WEBHOOK_SECRET`, plus a timestamp replay window |

Privacy (Kenya Data Protection Act 2019, see research.md §5): Vinita says at the start of every call that she is an AI assistant. Call audio is processed by ElevenLabs (STT/TTS) and transcripts by Google Gemini, both outside Kenya. The cross-border basis must be confirmed before go-live.
