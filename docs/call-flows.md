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
choose_intent ─┬─► book:        doctor or clinic ─► find_slots ─► choose_slot ─► read back + yes ─► book ─► status + reference ─► wrap_up
               ├─► reschedule:  list_upcoming ─► pick ─► find_slots ─► choose_slot ─► read back + yes ─► reschedule ─► wrap_up
               ├─► cancel:      list_upcoming ─► pick ─► confirm ─► cancel ─► wrap_up
               └─► other / human ─► transfer.requested (caller_request)
wrap_up ─► "anything else?" ─► end (session.ended outcome=completed|no_action)
```

| Node | Tools (functions) the LLM may call | Backend calls |
|---|---|---|
| identify | `lookup_patient()` | `GET /patients?phone=` |
| verify_identity | `verify_dob(date_of_birth)` | — (compared locally to lookup result) |
| register_patient | `register_patient(first_name, last_name, date_of_birth, caller_confirmed)`: one detail at a time; the name is spelled back and the date of birth repeated, and nothing is saved until the caller says it's right | `POST /patients` (provisional; a duplicate returns the existing record) |
| choose_intent | `choose_intent(intent)` | — |
| doctor / slots | `find_doctors(query)`, `select_doctor(doctor_id)` or `select_clinic(department)` (any doctor), `find_slots(preferred_date, part_of_day)`, `choose_slot(start_at)` | `GET /departments`, `GET /practitioners`, `GET /availability` |
| confirm | `confirm_booking(confirmed)`: books only on the caller's yes; `409` (just taken) → offer other times | `POST /appointments` or `POST /appointments/{id}/reschedule` |
| reschedule / cancel | `list_upcoming()`, `pick_appointment(appointment_id)`, `cancel_appointment(confirmed)` | `GET /appointments`, `PATCH`, `POST …/cancel` |
| any | `transfer_to_human(reason)`, `end_call()` | webhook |

After booking, Vinita says what is true for the booking's status: `pending` → *request received, the hospital will confirm*; `pending_payment` → *M-Pesa prompt to pay*; `approved` → *confirmed*. She reads the reference character by character ("A P T, 7 K 3 Q X 9"). Cancelling asks for a reason, which the backend requires.

After a booking, the confirmation is also emailed ([followups.md](followups.md)). If the patient has no email on record, Vinita offers to send one: the caller spells the address, she reads it back letter by letter, and uses it only on their *yes* (`email_answer`). It's optional.

Every call ends with a **fixed goodbye** in the caller's language, spoken whatever the AI does: "Thank you for calling Guru Nanak Hospital. Goodbye." on calls to the hospital, or "Thank you for your time. Goodbye from Guru Nanak Hospital." on calls Vinita places. Emergency calls end with a fixed "call 999 or 112 now" line.

Slots are offered **at most 3 at a time**, spoken naturally ("Tuesday at 10:30 or 11:15 in the morning").

## Survey flow (outbound)

```
greeting + "am I speaking with <first name>?" ─┬─ someone else ─► "we'll try another time" ─► end (no_action)
                                                ├─ wrong number ─► escalation.raised (wrong_number) ─► end (no_action)
                                                └─ yes ─► visit date + doctor ─► consent ("2 minutes?") ─┬─ no ─► end (declined)
                                                                                                         └─ yes
overall (1–5) ─► doctor (1–5) ─► waiting time (1–5) ─► cleanliness (1–5) ─► comment (open)
─► health check ("are you feeling better?") ─► save ─► thank you ─► end (completed)
```

- **Nothing about the visit is said until the patient confirms who they are**: not the doctor, the date, the full name or the reason (Kenya Data Protection Act 2019). Whoever else answers hears only that the hospital will try again.
- The patient may answer in words ("very good" / "nzuri sana" → 5, "sawa" → 3). The LLM maps it, and the agent repeats the score back when it is unclear.
- "Skip" or "don't know" → `null` for optional ratings. `overall_rating` is required: ask once more, then record 3 if the patient insists on neutral.
- After `save`, the answers always ride the `session.ended` webhook (`data.survey`). `POST /appointments/{id}/feedback` is also tried and used once the backend has it:
  - overall ≤ 2, or any complaint in the comment → `escalation.raised` (`low_rating` / `complaint`)
  - patient not feeling better → `escalation.raised` (`health_concern`, high) and an offer to book a follow-up (switches to the booking flow's `find_slots`)
- "Call me later" → `escalation.raised` (`callback_requested`) with the requested time in `note`, outcome `no_action`.
- Target length: under 3 minutes.
