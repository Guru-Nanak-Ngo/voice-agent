# Call flows

Status: **Draft** · Implemented with Pipecat Flows in `src/voice_agent/flows/`

Both flows share global rules:

- **Persona:** the agent is **Vinita** (`AGENT_NAME`), using ElevenLabs voice `c2o6EMV8s1tFM7gcj0mI` (`ELEVENLABS_VOICE_ID`). She speaks English and Kiswahili, and says she is an AI assistant whenever asked.
- **Opening disclosure (every call):** "Namaste, I'm Vinita, Guru Nanak Hospital's automated assistant. This call may be recorded for quality." The caller can say "human" at any time.
- **Emergency detection (every patient sentence, LLM; no keyword lists):** each final transcript, plus the last few turns, goes to a Gemini triage check (`safety/triage.py`) that runs alongside the conversation without slowing it. It judges *meaning* in English, Kiswahili or Sheng. "My chest X-ray results" is not chest pain, and "she fainted and isn't breathing" is an emergency even with no stock phrase. If it says emergency with confidence ≥ `TRIAGE_MIN_CONFIDENCE` (0.5), Vinita stops the current task. In the caller's language, she tells them to call **999 or 112** or come to the emergency department, sends `transfer.requested` (reason `emergency`, with the triage reason as `note`), and ends the flow. Second safety net: the conversation LLM has a `report_emergency` tool. A triage timeout or error never breaks the call. A Gemini safety-filter block on the triage input counts as an emergency.
- **Language:** use `session.language`, else ask "English or Kiswahili?" and switch language. Callers often mix the two (and Sheng); Vinita follows the language they mostly use.
- **Times in Kiswahili use the Swahili clock** (6 hours behind: 07:00 = *saa moja asubuhi*, 10:30 = *saa nne na nusu asubuhi*, 19:00 = *saa moja usiku*). Reading "10:30" literally would tell the patient 16:30. The conversion is done in code (`flows/timefmt.py`): every slot or appointment in a function result carries `say.en` / `say.sw`, and Vinita reads those instead of converting times herself.
- **Never confirm what the backend has not confirmed.** Read back the details, and get a "yes" before every write.

## Booking flow (inbound)

```
greeting ─► identify ─┬─► (unknown number) register_patient ─┐
                      └─► verify_identity (DOB) ─────────────┴─► choose_intent
choose_intent ─┬─► book:        department/doctor ─► find_slots ─► hold ─► confirm ─► create ─► wrap_up
               ├─► reschedule:  list_upcoming ─► pick ─► find_slots ─► hold ─► confirm ─► update ─► wrap_up
               ├─► cancel:      list_upcoming ─► pick ─► confirm ─► cancel ─► wrap_up
               └─► other / human ─► transfer.requested (caller_request)
wrap_up ─► "anything else?" ─► end (session.ended outcome=completed|no_action)
```

| Node | Tools (functions) the LLM may call | Backend calls |
|---|---|---|
| identify | `lookup_patient()` | `GET /patients?phone=` |
| verify_identity | `verify_dob(date_of_birth)` | — (compared locally to lookup result) |
| register_patient | `register_patient(name, date_of_birth)` | `POST /patients` |
| choose_intent | `choose_intent(intent)` | — |
| find_slots | `find_doctors(department, doctor_name)`, `find_slots(doctor_id, preferred_date, part_of_day)` | `GET /departments`, `/doctors`, `/doctors/{id}/slots` |
| hold / confirm | `hold_slot(doctor_id, start_at)`, `confirm_booking(confirmed)` | `POST /appointments/holds`, `POST /appointments` |
| reschedule / cancel | `list_upcoming()`, `pick_appointment(appointment_id)`, `cancel_appointment(confirmed)` | `GET /appointments`, `PATCH`, `POST …/cancel` |
| any | `transfer_to_human(reason)`, `end_call()` | webhook |

Slots are offered **at most 3 at a time**, spoken naturally ("Tuesday at 10:30 or 11:15 in the morning").

## Survey flow (outbound)

```
greeting (name, visit date, doctor) ─► consent ("2 minutes?") ─┬─ no ─► declined ─► end (declined)
                                                               └─ yes
overall (1–5) ─► doctor (1–5) ─► waiting time (1–5) ─► cleanliness (1–5) ─► comment (open)
─► health check ("are you feeling better?") ─► save ─► thank you ─► end (completed)
```

- The patient may answer in words ("very good" / "nzuri sana" → 5, "sawa" → 3). The LLM maps it, and the agent repeats the score back when it is unclear.
- "Skip" or "don't know" → `null` for optional ratings. `overall_rating` is required: ask once more, then record 3 if the patient insists on neutral.
- After `save` (`POST /appointments/{id}/feedback`):
  - overall ≤ 2, or any complaint in the comment → `escalation.raised` (`low_rating` / `complaint`)
  - patient not feeling better → `escalation.raised` (`health_concern`, high) and an offer to book a follow-up (switches to the booking flow's `find_slots`)
- "Call me later" → `escalation.raised` (`callback_requested`) with the requested time in `note`, outcome `no_action`.
- Target length: under 3 minutes.
