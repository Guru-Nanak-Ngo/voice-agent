# Voice Agent Research: Booking & Post-Visit Survey

Date: 2026-11-28 · Backend checked at `Guru-Nanak-Ngo/backend@45c5dad`

The agent has two jobs:

1. **Booking agent (mostly inbound):** a patient calls, is identified, then books, reschedules or cancels an appointment.
2. **Survey agent (outbound):** after a visit, the agent calls the patient, asks how the service was, records the answers in the backend, and escalates complaints to staff.

---

## 1. How production booking voice agents are built

Across 2026 write-ups the architecture is consistently layered. The voice layer is treated as a commodity, and most of the effort goes into integration and state.

| Layer | Responsibility | Notes |
|---|---|---|
| Telephony | Phone number, SIP trunk, inbound/outbound calls, transfer to a human | 8 kHz phone audio. Pick an STT/TTS tuned for it |
| Speech | STT (speech→text), TTS (text→speech), VAD and turn detection | Streaming everywhere, to keep latency low |
| Orchestration | Conversation state, prompts, tool calls, agent handoffs | Framework: LiveKit Agents / Pipecat / managed platform |
| Tools / integration | Patient lookup, slot search, booking, cancel, save survey | **The hard part.** Must call the HMS backend |
| Safety | Emergency detection, human escalation, consent, PII handling | Never "guess" a booking. A booking only counts once the backend confirms it |

Patterns that recur in the sources:

- **Schema-constrained tools.** The LLM never writes to the database directly. It calls a small set of typed tools (`find_patient`, `list_available_slots`, `book_appointment`, `reschedule`, `cancel`), and the backend validates every call.
- **Temporary slot hold (lock).** Hold a slot for about 2–5 minutes while the patient confirms, so two callers can't take the same slot.
- **Read-back confirmation.** Repeat doctor, date, time and patient name, and get an explicit "yes" before calling `book_appointment`.
- **Escalation.** Emergency keywords (chest pain, bleeding, unconscious…) end the flow at once with emergency instructions and a transfer to staff. Repeated misunderstanding or a direct "talk to a human" request triggers a warm transfer to reception.
- **Identity verification.** Check the caller ID against the patient's phone, then confirm one more factor (date of birth or registered name) before revealing or changing any appointment.

## 2. How post-visit survey voice agents work

- **Trigger:** a visit is marked complete → an event or scheduled job queues a survey call. Vendors call 24–72 hours after the visit.
- **Eligibility check before dialing:** the patient consented to calls, wasn't surveyed recently, isn't deceased or admitted, and the call falls within calling hours (for example 10:00–19:00 local). Retry 2–3 times, then give up.
- **Short structured script, 3–5 questions:**
  1. Overall rating 1–5 (or 0–10 NPS: "How likely are you to recommend…")
  2. Doctor / staff behaviour
  3. Waiting time
  4. Cleanliness / facilities
  5. Open question: "Anything we could do better?"
- **Escalation:** a low score (≤2) or a complaint keyword creates a follow-up ticket for the hospital admin. If the patient reports a worsening condition, the agent advises them to come in or transfers the call. Research indexed by AHRQ found that automated follow-up calls surface patients who are *not improving*, so this path matters clinically.
- **Store:** structured scores plus the free-text answer, plus sentiment, linked to the appointment.
- **Evidence:** vendor figures claim higher response rates than SMS or mail (unverified). Independent studies are thin, so we should measure our own completion rate.

A survey fits a **fixed, state-machine flow** better than a free-form agent: every question is a node, and the LLM only parses the answer into a score.

## 3. Framework options

| Option | Type | Telephony | Fit for us |
|---|---|---|---|
| **LiveKit Agents** (Python) | Open source, self-host or LiveKit Cloud | Built-in SIP: inbound, outbound (`create_sip_participant`), warm transfer examples | Strong. Multi-agent handoff (`Agent` classes, `session.userdata`), function tools, outbound calling recipe |
| **Pipecat** (+ Pipecat Flows, now in core as `pipecat.flows`) | Open source, Python | Via transport (Twilio/Plivo/Exotel WebSocket, Daily SIP) | Strong. Flows suits the survey state machine. Documented Indian stack: Exotel/Plivo + Pipecat + Sarvam |
| Vapi | Managed | Built in | Fastest to prototype. Less control, per-minute cost, data leaves our infrastructure |
| Retell | Managed | Built in | No-code focus. Least flexible |

**Decision (updated 2026-11-28): Pipecat (Python) as a FastAPI service.** The backend owns VoIP: numbers, the provider account, dialing, transfers. So the agent doesn't need its own SIP/WebRTC stack. It only needs to accept the provider's media-stream WebSocket. Pipecat does that natively: `FastAPIWebsocketTransport`, plus built-in serializers for Exotel, Twilio, Plivo, Telnyx, Vonage and Jambonz, and `parse_telephony_websocket` to detect the provider. Pipecat Flows (core `pipecat.flows` since 1.5) fits the fixed survey script and the booking state machine. Pinned version: `pipecat-ai==1.17.0`. LiveKit Agents was the earlier pick, when we assumed the agent would own telephony.

See [architecture.md](architecture.md) for the integration design.

## 4. Language & speech providers (India: Hindi / Punjabi / English)

| Provider | Languages | Notes |
|---|---|---|
| **Sarvam AI** | Hindi, Punjabi, + 9 Indic | STT + TTS (+ LLM). TTS tuned for 8 kHz phone audio. India-hosted. Documented with Exotel, Pipecat and Vapi |
| **Soniox** | Strong Punjabi | STT + streaming TTS. Pipecat and LiveKit integrations. Claims <200 ms STT (vendor figure) |
| Deepgram / ElevenLabs | English, Hindi (Hinglish) | Good English/Hinglish. Punjabi coverage unclear |
| Azure Speech | Hindi, Punjabi | Exotel recommends it for Punjabi STT |

Telephony carriers with SIP in India: **Exotel, Plivo, Telnyx, Twilio.** We need an Indian DID number and an outbound SIP trunk.

Plan: make STT/TTS pluggable through config, and benchmark Sarvam vs. Soniox on real Hinglish and Punjabi call audio before committing.

**Decision (2026-11-28): ElevenLabs for both STT and TTS** (product choice).

| | Model | Languages | Pipecat class |
|---|---|---|---|
| STT | `scribe_v2_realtime` | en, hi, pa (auto-detect when the session has no language) | `ElevenLabsRealtimeSTTService` |
| TTS (default) | `eleven_v4_turbo` | en, hi, pa | `ElevenLabsDialogueTTSService` (Text-to-Dialogue WebSocket) |
| TTS (optional) | `eleven_flash_v2_5` | en, hi (**no Punjabi**) | `ElevenLabsTTSService` (multi-stream WebSocket) |

- The v2.5 flash/turbo models don't support Punjabi, and the v3/v4 models aren't served on the standard TTS WebSocket. So the agent picks the class from the model, and any Punjabi or unknown-language call uses `eleven_v4_turbo`, even when flash is configured (`pipeline/services.py`).
- One voice is used for all languages: Vinita, `ELEVENLABS_VOICE_ID=c2o6EMV8s1tFM7gcj0mI` (chosen 2026-11-28). Check it on 8 kHz phone audio in Hindi and Punjabi.
- Turn-taking stays on our Silero VAD (Scribe `commit_strategy=manual`).
- To check: Punjabi accuracy on real calls, end-to-end latency with v4_turbo compared with flash, and ElevenLabs data residency and retention for DPDP.

## 5. Compliance (India, DPDP Act 2023): to confirm with legal

Practitioner guidance, not legal advice:

- At call start, disclose that the call is handled by an AI assistant and may be recorded, and offer a way to decline or reach a human.
- Ask for consent **per purpose**: recording for quality is separate from using recordings for model training. Never send recordings to train third-party models.
- Recordings and transcripts containing health information need data minimisation, retention limits, an access audit, and erasure on request.
- Don't use voice biometrics for identity (biometric data is high-sensitivity).
- Prefer India-hosted processing (Sarvam, a self-hosted LiveKit worker).

## 6. Backend gap analysis (what the voice agent needs from `backend`)

The backend currently exposes **auth, users, roles/permissions only** (`docs/auth.md`, `docs/users.md`, `docs/roles-permissions.md`). Appointment permissions are defined in `config/rbac.php` (`appointments.view/create/update/cancel`), but **no appointment, doctor, schedule or patient endpoints exist yet.**

The voice agent needs:

| Need | Proposed endpoint | Status |
|---|---|---|
| Machine auth for the agent | Service account user with a `voice_agent` role (or a scoped Sanctum token) | Missing role |
| Find patient by phone | `GET /api/v1/patients?phone=+91…` | Missing |
| Register new patient (minimal) | `POST /api/v1/patients` | Missing |
| List departments / doctors | `GET /api/v1/doctors?department=` | Missing |
| Available slots | `GET /api/v1/doctors/{id}/slots?date=` | Missing |
| Hold a slot | `POST /api/v1/appointments/holds` (TTL) | Missing |
| Book / reschedule / cancel | `POST/PATCH/DELETE /api/v1/appointments` | Missing (perms exist) |
| Patient's upcoming appointments | `GET /api/v1/appointments?patient_id=&status=upcoming` | Missing |
| Completed visits awaiting survey | `GET /api/v1/appointments?status=completed&survey=pending` or webhook | Missing |
| Save survey response | `POST /api/v1/appointments/{id}/feedback` | Missing (no `feedback.*` permissions) |
| Escalation ticket | `POST /api/v1/feedback/{id}/escalate` or notification | Missing |
| Call log / audit | Reuse audit logs + `X-Request-Id` per call | Partially exists |

The agent will follow the backend conventions: the `/api/v1` envelope, `Accept: application/json`, `Bearer` token, ULID ids, and `X-Request-Id` = call id.

Until these endpoints land, the agent can be built against a **mock backend client** that follows the same contracts.

## 7. Proposed project structure

> Superseded: the implemented layout is in the repository [README](../README.md#project-structure). The original proposal is kept below for reference.

```
voice-agent/
├── README.md
├── pyproject.toml              # uv / pip; Python 3.12
├── .env.example                # LIVEKIT_*, SIP_TRUNK_ID, STT/TTS/LLM keys, BACKEND_URL, BACKEND_TOKEN
├── Dockerfile
├── docs/
│   ├── research.md             # this file
│   ├── call-flows.md           # booking + survey flow diagrams
│   └── backend-contract.md     # endpoints the agent relies on
├── src/voice_agent/
│   ├── main.py                 # worker entrypoint (inbound dispatch)
│   ├── config.py               # pydantic-settings
│   ├── agents/
│   │   ├── base.py             # shared greeting, consent, emergency guard
│   │   ├── reception.py        # identify caller → route to booking / human
│   │   ├── booking.py          # book / reschedule / cancel
│   │   └── survey.py           # post-visit survey (fixed question nodes)
│   ├── tools/                  # LLM function tools (thin; call services)
│   │   ├── patients.py
│   │   ├── appointments.py
│   │   ├── feedback.py
│   │   └── transfer.py         # warm transfer to reception
│   ├── backend/
│   │   ├── client.py           # httpx client, envelope parsing, retries, X-Request-Id
│   │   ├── models.py           # pydantic models mirroring backend resources
│   │   └── mock.py             # in-memory fake until backend endpoints exist
│   ├── prompts/                # system prompts per agent & language (en, hi, pa)
│   ├── speech/                 # STT/TTS/LLM provider factory (Sarvam, Soniox, …)
│   ├── outbound/
│   │   ├── dialer.py           # create SIP participant for survey calls
│   │   └── scheduler.py        # poll/webhook → eligibility → queue → retries
│   └── safety/
│       ├── emergency.py        # red-flag detection
│       └── pii.py              # redact transcripts before logging
├── tests/
│   ├── unit/                   # tools, backend client, eligibility rules
│   └── evals/                  # scripted conversations (LiveKit test harness / LLM judge)
└── .github/workflows/ci.yml    # lint (ruff), type check, tests
```

Design rules:

- **Tools are thin.** All business rules (slot validity, double booking) live in the backend. The agent only orchestrates.
- **One `BackendClient`**, swappable for `mock.py` in tests and local development.
- **Prompts live in files** per language. Keep them out of the code.
- **Evals are part of CI:** scripted caller conversations (happy path, reschedule, emergency, angry survey respondent, Punjabi caller) must pass before merge.

## 8. Open decisions

1. Framework: LiveKit Agents (recommended) or Pipecat.
2. Telephony carrier: Exotel / Plivo / Twilio / Telnyx, which depends on number availability and cost.
3. Languages for v1: English + Hindi first, or Punjabi from day one?
4. LLM: hosted (OpenAI / Anthropic / Gemini) or India-hosted (Sarvam).
5. The backend team needs to add the appointments, doctors/slots and feedback modules (§6).

---

## Sources

- [Healthcare voice scheduling: the coordination gap (DEV)](https://dev.to/aarhamforensics_eb3c024eb/ai-technology-for-healthcare-voice-scheduling-the-coordination-gap-framework-19dn)
- [How voice AI books appointments directly into EHRs (DEV)](https://dev.to/vaiu-ai/how-voice-ai-books-appointments-directly-into-ehrs-1k3d)
- [AI voice agents for healthcare (Tata Communications)](https://www.tatacommunications.com/knowledge-base/voice-ai/ai-voice-agents-for-healthcare)
- [Toward Trustworthy LLM Agents (arXiv)](https://www.alphaxiv.org/abs/2607.05055.md)
- [ElevenAgents inbound scheduling agent](https://elevenlabs.io/sv/blog/elevenagents-for-healthcare-build-an-inbound-appointment-scheduling-agent)
- [Vapi patient follow-up agent](https://vapi.ai/custom-agents/patient-followup-agent)
- [HCAHPS surveys with AI voice agents (CallSphere)](https://callsphere.ai/blog/hcaps-patient-experience-surveys-ai-voice-agents)
- [AHRQ PSNet: automated vs live follow-up calls](https://psnet.ahrq.gov/node/43388/psn-pdf)
- [Voice agents for patient follow-ups (DEV)](https://dev.to/vaiu-ai/the-silent-shift-to-voice-agents-for-patient-follow-ups-836)
- [LiveKit: Retell vs Vapi vs LiveKit](https://livekit.com/blog/retell-vs-vapi-vs-livekit)
- [AssemblyAI: Vapi vs Pipecat vs LiveKit](https://assemblyai.com/blog/vapi-vs-pipecat-vs-livekit)
- [Telnyx: voice AI orchestration tools](https://telnyx.com/resources/voice-ai-orchestration-tools)
- [WebRTC.ventures: managed vs custom voice AI](https://webrtc.ventures/2026/07/voice-ai-comparison-managed-vs-custom/)
- [LiveKit docs: agents & handoffs](https://docs.livekit.io/agents/logic/agents-handoffs.md)
- [LiveKit docs: outbound calls](https://docs.livekit.io/telephony/making-calls/outbound-calls.md)
- [LiveKit docs: warm transfer](https://docs.livekit.io/telephony/features/transfers/warm.md)
- [livekit-examples/python-agents-examples (telephony)](https://github.com/livekit-examples/python-agents-examples)
- [Pipecat Flows examples](https://docs.pipecat.ai/pipecat/flows/examples)
- [Pipecat Flows guide](https://docs.pipecat.ai/guides/features/pipecat-flows)
- [Soniox: Pipecat voice agent](https://soniox.com/docs/integrations/pipecat/voice-agent)
- [Sarvam AI voice agents](https://www.sarvam.ai/products/voice-agents.md)
- [Sarvam + Exotel integration](https://docs.sarvam.ai/api/integration/build-voice-agent-with-exotel.md)
- [Exotel: supported languages & recommended stacks](https://docs.exotel.com/intelligent-voice-agents/voice-ai-supported-languages-and-recommended-stacks)
- [Plivo: Pipecat + Sarvam + OpenAI](https://docs.plivo.com/docs/voice-agents/audio-streaming/integration-guides/pipecat/sarvam-openai)
- [Soniox Punjabi](https://soniox.com/platform/punjabi)
- [Haptik: voice AI for Indian languages](https://www.haptik.ai/blog/voice-ai-agents-for-indian-languages)
- [Exotel: call recording compliance in India](https://exotel.com/glossary/call-recording-compliance-in-india/)
- [Caller.Digital: DPDP compliance checklist for voice AI](https://www.caller.digital/blog/dpdp-act-compliance-checklist-voice-ai-india)
- [KPMG: DPDP impact on healthcare](https://kpmg.com/in/en/insights/2025/12/the-privacy-prescription-impact-of-dpdp-act-and-rules-in-healthcare-and-life-sciences-sector.html)
