# Voice Agent Research: Booking & Post-Visit Survey

Date: 2026-11-28 · Backend checked at `Guru-Nanak-Ngo/backend@383ed6c` · **Hospital: Guru Nanak Hospital, Nairobi, Kenya**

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
- **Escalation.** A detected emergency (chest pain, bleeding, unconsciousness…; we detect it with an LLM, see §4b) ends the flow at once with emergency instructions and a transfer to staff. Repeated misunderstanding or a direct "talk to a human" request triggers a warm transfer to reception.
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
| **Pipecat** (+ Pipecat Flows, now in core as `pipecat.flows`) | Open source, Python | Via transport (Twilio/Plivo/Exotel WebSocket, Daily SIP) | Strong. Flows suits the survey state machine. Serializers for Telnyx and Twilio, the recommended carriers for Kenya |
| Vapi | Managed | Built in | Fastest to prototype. Less control, per-minute cost, data leaves our infrastructure |
| Retell | Managed | Built in | No-code focus. Least flexible |

**Update 2026-11-29:** the agent now owns VoIP. Its own SIP-over-WebSocket user agent (`telephony/ua.py`) registers on the hospital's Asterisk 22 PBX, and call media is WebRTC through Pipecat's `SmallWebRTCTransport` (aiortc). Pipecat's built-in SIP transport (baresip) was rejected because its Python wrapper allows only UDP/TCP/TLS, not the WSS the PBX requires. Live checks: REGISTER 200 OK on the PBX, and a local DTLS-SRTP/ICE connection between aiortc peers.

**Decision (updated 2026-11-28): Pipecat (Python) as a FastAPI service.** The backend owns VoIP: numbers, the provider account, dialing, transfers. So the agent doesn't need its own SIP/WebRTC stack. It only needs to accept the provider's media-stream WebSocket. Pipecat does that natively: `FastAPIWebsocketTransport`, plus built-in serializers for Exotel, Twilio, Plivo, Telnyx, Vonage and Jambonz, and `parse_telephony_websocket` to detect the provider. Pipecat Flows (core `pipecat.flows` since 1.5) fits the fixed survey script and the booking state machine. Pinned version: `pipecat-ai==1.17.0`. LiveKit Agents was the earlier pick, when we assumed the agent would own telephony.

See [architecture.md](architecture.md) for the integration design.

## 4. Languages, speech and telephony (Kenya)

> **Correction (2026-11-28):** the hospital is **Guru Nanak Hospital in Nairobi, Kenya**, not India. The earlier India-based research (Hindi/Punjabi, Sarvam/Soniox, Exotel, DPDP Act) is superseded by this section and §5.

**Languages: English + Kiswahili** (Kenya's two official languages; decided 2026-11-28). Callers often code-switch between English, Kiswahili and Sheng, so the prompt tells Vinita to follow whichever language the caller mostly uses.

**Speech: ElevenLabs for both STT and TTS** (product choice).

| | Model | Languages | Pipecat class |
|---|---|---|---|
| STT | `scribe_v2_realtime` | English, Kiswahili (`swa`); auto-detect when the session has no language | `ElevenLabsRealtimeSTTService` |
| TTS (default) | `eleven_v4_turbo` | English, Kiswahili | `ElevenLabsDialogueTTSService` (Text-to-Dialogue WebSocket) |
| TTS (optional) | `eleven_flash_v2_5` | English (**no Kiswahili**) | `ElevenLabsTTSService` (multi-stream WebSocket) |

- The v2.5 flash/turbo models don't support Kiswahili, and the v3/v4 models aren't served on the standard TTS WebSocket. So the agent picks the class from the model, and any Kiswahili or unknown-language call uses `eleven_v4_turbo`, even when flash is configured (`pipeline/services.py`).
- One voice for both languages: Vinita, `ELEVENLABS_VOICE_ID=c2o6EMV8s1tFM7gcj0mI` (chosen 2026-11-28). Check that it sounds natural in Kiswahili on 8 kHz phone audio.
- Turn-taking stays on our Silero VAD (Scribe `commit_strategy=manual`).
- **Live check (2026-11-29), Vinita's voice "Vinita Saini" (generated, tagged English, no languages verified by ElevenLabs):**
  - TTS `eleven_v4_turbo`: English and Kiswahili greetings each took 1.7–2.7 s via REST. Through Pipecat's streaming `ElevenLabsDialogueTTSService` at 8 kHz, a Kiswahili sentence came back as 16 chunks / 8.2 s of audio with no errors. Samples are in `samples/` (gitignored). **Voice approved by the project owner on 2026-11-29** after listening to the English and Kiswahili samples, including the 8 kHz phone versions.
  - STT: Scribe turned Vinita's own 8 kHz audio back into text almost perfectly, in Kiswahili ("kidigitali" for "kidijitali"; the streaming service gave "Polisana" for "Pole sana") and in English. Auto-detect was only 0.52 confident on Kiswahili (0.96 on English), so **the backend should pass `language` whenever it knows the patient's preference.**
  - The ElevenLabs key is restricted (no `user_read`). That's fine: the agent only needs TTS and STT.
- **Phone-call speech recognition fixes (2026-11-29, from a live call that only caught "Eee, hello?" / "Alô?"):** reproduced with a quiet 8 kHz Kiswahili caller and no language set. Scribe's open auto-detection transcribed it as **Ukrainian/Serbian** ("Хабари." "Він лягнув…"). Two fixes:
  1. Scribe is always given a primary language (the call's, else `STT_DEFAULT_LANGUAGE=sw`), with the other Kenyan language as `secondary_languages`, so it never guesses among all languages.
  2. The pause that ends a sentence went from Pipecat's 0.2 s to 0.8 s (`VAD_STOP_SECS`). 0.2 s chopped phone speech into fragments ("Vina langu." / "12:00.") that lost the context of dates and numbers.

  After the fixes, the same caller came out as "Habari, vina langu ni Wanjiku Kamau na nilizaliwa tarehe kumi na mbili, mwezi wa nne, mwaka elfu moja mia tisa tisini.", and `register_patient(1990-04-12)` ran. English: "My name is Peter Opieno… born on the 3rd of March, 1988". Names are still the weakest part.
- **Turn-taking fix (2026-11-29, second live report: "not getting me, repeats the first message"):** the 0.8 s Pipecat VAD pause conflicted with Pipecat's default Smart Turn analyzer, which is English-trained and assumes 0.2 s. Its wait for the transcript "collapsed to 0 s", so turns ended before your words were transcribed, and Vinita replied to nothing and repeated her request. A short "yeah" or line echo could also cut her off. Now:
  - Pipecat VAD stays at 0.2 s.
  - Scribe segments sentences itself (`commit_strategy=VAD`, 0.8 s silence).
  - The turn ends on a speech timeout (1.0 s of silence **and** a transcript present).
  - While Vinita speaks, it takes 3 words to interrupt her (`MinWordsUserTurnStartStrategy`).

  Verified: the quiet Kiswahili caller came out word-perfect, then `register_patient(1990-04-12)`. An English caller saying "Yeah." mid-greeting no longer cut her greeting short, then `verify_identity` with the correct name. The prompt also now forbids guessed function arguments: she had called `choose_intent(book)` before the caller said anything.
- **First full live booking by phone (2026-11-29):** register → intent → doctor → slots → hold → read-back → confirm, all on the caller's spoken answers, with replies 1–3 s after the caller stopped. Two bugs it found, now fixed: (1) right after booking she *silently* called `anything_else(no)` and `end_call`, so the caller never heard the confirmation; (2) `choose_intent` called with no arguments crashed. Functions that record the **caller's answer** are now refused in code (`needs_caller_answer`) unless the caller has spoken since that step began. A missing intent makes her ask instead of crashing.
- **Swahili clock:** Kiswahili times run 6 hours behind (10:30 = *saa nne na nusu asubuhi*). `flows/timefmt.py` converts them in code, and function results carry `say.sw`. Live check: given 10:30 / 11:00 / 11:45 slots, Vinita (flash-lite) offered *saa nne na nusu asubuhi, saa tano asubuhi, au saa sita kasorobo mchana*.
- To check: Kiswahili/Sheng accuracy on real calls, and end-to-end latency with v4_turbo.

**Telephony.** *Superseded 2026-11-29: the agent owns VoIP as an extension on the hospital's Asterisk PBX (SIP over WSS + WebRTC); see [architecture.md](architecture.md). The carrier options below matter only for the PBX's own trunk.*

| Option | Kenya | Pipecat support | Notes |
|---|---|---|---|
| **Telnyx** | Kenyan DIDs on a SIP trunk, sold as "AI-ready" | ✅ serializer | Recommended first choice. Check the Kenya DID document requirements |
| **Twilio** | Kenyan local numbers (about $16/month), regulatory bundle required | ✅ serializer | No two-way SMS in Kenya. Twilio has had carrier incidents with calls to Kenya |
| Africa's Talking | The main Kenyan voice API | ❌ | XML-driven (`<Say>`, `<Play>`, `<Dial>`), with no raw-audio WebSocket found. Would need SIP → jambonz gateway (Pipecat has a jambonz serializer) |
| Local SIP trunk (e.g. Safaricom) + jambonz | Local numbers, local routing | via jambonz | More operations work. An option if cost or number availability rules out the others |

**Emergency numbers:** 999 and 112 (national, free on all networks). Vinita tells callers to use either, and transfers to the hospital's emergency desk. Nairobi also has ambulance lines (e.g. Kenya Red Cross E-Plus, toll-free 1514). The hospital may prefer to give its own ambulance number instead.

## 4b. LLM and emergency triage (decided 2026-11-29)

**LLM: Google Gemini** (product choice). **Current default: `gemini-3.5-flash-lite`** for both the conversation and the triage check (decided 2026-11-29). Google's API docs list it, with 3.8 Flash, as the models for new projects. Change with `LLM_MODEL` / `TRIAGE_MODEL`.

**Why not `gemini-3.8-flash` yet (tested 2026-11-29):** the project's key is on the **free tier**. On it, every Flash model (3.5–3.8) returned `504 DEADLINE_EXCEEDED`, even for "Say hi", while flash-lite answered in about 1 s. The free tier also caps flash-lite at **15 requests/minute**. Vinita makes about 2 requests per caller sentence (reply + triage), so one call can hit the cap; triage then quietly returns no verdict. Free-tier inputs may also be used by Google to improve its products, which is **not acceptable for patient health data** (Kenya DPA 2019). **Before real patients: enable billing on the Google project, then re-run `tests/evals` on `gemini-3.8-flash` and switch if it passes.**

Live results on `gemini-3.5-flash-lite` (2026-11-29):
- Triage eval: **13/13** (7 emergencies caught, 6 routine calls incl. "X-ray ya kifua", a past seizure and a waiting-time complaint correctly not flagged). Slowest response 2.2 s, within the 4 s timeout.
- Function calling with Vinita's real prompts and functions: Kiswahili greeting with AI disclosure. DOB spoken in Kiswahili words became `verify_identity(1985-04-12)`. "Nataka ku-book appointment na daktari wa ngozi" became `choose_intent(book)`. "baba yangu ameanguka… hapumui" mid-booking became `report_emergency`. All under 2 s.
- Not yet checked: full multi-turn booking and survey calls end-to-end on audio, and Sheng-heavy callers. Flash-lite is a smaller model, so re-check conversation quality before go-live.

**No hard-coded emergency keywords.** A keyword list misses paraphrases and Sheng ("amezimia" vs "ameanguka hajibu"), and false-alarms on "chest X-ray". Instead:

1. Every final patient utterance, with the last 6 turns of context, is sent to Gemini with a triage instruction and a **JSON schema** (`emergency`, `category`, `confidence`, `reason`). It runs as a background task, so the conversation never waits for it.
2. `emergency && confidence >= 0.5`: the flow jumps to an emergency step. Vinita gives 999/112 advice in the caller's language and asks the backend for a live transfer. The threshold is low on purpose: a false alarm costs a transfer, a miss can cost a life.
3. Belt and braces: the conversation LLM also has a `report_emergency` tool. A triage timeout (4 s) or API error is logged and the call continues.
4. Gemini safety filters are relaxed to `BLOCK_ONLY_HIGH` for medical content (self-harm and injury descriptions must not be blocked). If triage input is still blocked, that is treated as an emergency.
5. `tests/evals/test_triage_live.py` holds English and Kiswahili emergency and routine cases (including traps like "X-ray ya kifua", or a past seizure). Run it with a real `GOOGLE_API_KEY` before go-live and after any model or prompt change, and add real anonymised cases over time.

Cost and latency: one extra small Gemini call per patient sentence (a few hundred tokens). It doesn't add to Vinita's response time.

## 5. Compliance (Kenya Data Protection Act 2019): to confirm with legal

Practitioner guidance, not legal advice:

- **Health data is "sensitive personal data"** under the DPA 2019 (Part V, ss. 44–46). It needs stricter handling in collection, use, transfer and retention. The ODPC has a *Guidance Note on Processing of Health Data*, and the Digital Health Act 2023 also applies.
- The hospital, and possibly us as a processor, must be **registered with the ODPC** as data controller/processor.
- At call start, disclose that the call is handled by an AI assistant and may be recorded, and offer a way to decline or reach a human. Get consent per purpose: recording for quality is separate from model training. Never let recordings train third-party models.
- **Cross-border transfer:** ElevenLabs and the LLM provider process audio and text outside Kenya. Sending sensitive data abroad needs a lawful basis and appropriate safeguards, and sources indicate it may need explicit consent and ODPC approval. **Confirm before go-live.** Ask ElevenLabs about zero-retention or data-residency options.
- Data minimisation: the agent stores nothing itself. Transcripts go to the backend only if `SEND_TRANSCRIPTS=true` and the patient consented. Honour erasure requests via the backend.
- Don't use voice biometrics for identity (biometric data is also sensitive).
- Check the Kenya Information and Communications Act / Communications Authority rules on unsolicited calls before running outbound survey campaigns.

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
│       ├── triage.py           # LLM emergency triage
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
- **Evals are part of CI:** scripted caller conversations (happy path, reschedule, emergency, angry survey respondent, Kiswahili caller) must pass before merge.

## 8. Open decisions

1. ~~Framework~~: **Pipecat** (decided).
2. ~~Speech~~: **ElevenLabs** STT + TTS (decided). ~~Languages~~: **English + Kiswahili** (decided).
3. Telephony carrier for Kenyan numbers: Telnyx (recommended) / Twilio / Africa's Talking via jambonz (backend team's call).
4. ~~LLM~~: **Google Gemini** (decided). Still open: whether the cross-border transfer is acceptable under DPA 2019.
5. The backend team needs to add the appointments, doctors/slots and feedback modules (§6).
6. Emergency guidance: 999/112 only, or also the hospital's own ambulance number?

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
- (India-era, superseded) [Soniox Punjabi](https://soniox.com/platform/punjabi)
- [Haptik: voice AI for Indian languages](https://www.haptik.ai/blog/voice-ai-agents-for-indian-languages)
- [Exotel: call recording compliance in India](https://exotel.com/glossary/call-recording-compliance-in-india/)
- [Caller.Digital: DPDP compliance checklist for voice AI](https://www.caller.digital/blog/dpdp-act-compliance-checklist-voice-ai-india)
- [KPMG: DPDP impact on healthcare](https://kpmg.com/in/en/insights/2025/12/the-privacy-prescription-impact-of-dpdp-act-and-rules-in-healthcare-and-life-sciences-sector.html)
- [Kenya emergency contacts (Standard Media)](https://www.standardmedia.co.ke/business/amp/national/article/2001432592/emergency-numbers-you-should-have-over-the-holiday)
- [How to contact emergency services in Nairobi (HapaKenya, 2026)](https://hapakenya.com/2026/03/09/how-to-contact-emergency-services-in-nairobi-nationwide)
- [Kenya Data Protection Act 2019 (ODPC)](https://www.odpc.go.ke/wp-content/uploads/2024/02/TheDataProtectionAct__No24of2019.pdf)
- [ODPC Guidance Note on Processing of Health Data](https://www.odpc.go.ke/wp-content/uploads/2024/02/ODPC-Guidance-Note-on-Processing-of-Health-Data.pdf)
- [PwC: consent as lawful basis under Kenya's DPA](https://www.pwc.com/ke/en/assets/pdf/consent-lawful-basis-under-kenyas-data-protection-act.pdf)
- [Clyde & Co: health data protection in Kenya (2026)](https://www.clydeco.com/fr/insights/2026/03/health-data-protection-in-kenya-strategic-complian)
- [Telnyx Kenya numbers](https://telnyx.com/phone-numbers/kenya) · [Telnyx Kenya DID requirements](https://support.telnyx.com/en/articles/5466736-kenya-did-requirements)
- [Twilio Kenya voice guidelines](https://www.twilio.com/en-us/guidelines/ke/kenya--voice-guidelines---twilio) · [Twilio Kenya voice pricing](https://www.twilio.com/voice/pricing/ke)
- [Africa's Talking Voice API](https://apis.io/apis/africastalking/africastalking-voice-api/)
- [Gemini API models](https://ai.google.dev/gemini-api/docs/models) · [Gemini API release notes](https://ai.google.dev/gemini-api/docs/changelog) · [Gemini model versions and lifecycle](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/model-versions)
