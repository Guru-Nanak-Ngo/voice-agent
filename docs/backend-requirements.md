# What the voice agent needs from the backend

Status: **Proposed**, for the backend team · Checked against `backend@dd3c4fd` (the backend now has patients, scheduling, appointments, fees and M-Pesa; the agent client still has to be aligned with them)

Today the backend has auth, users, roles/permissions and audit logs. `config/rbac.php` already defines `appointments.*` and `patients.*` permissions, but **none of the endpoints below exist yet.** Until they do, the agent runs against an in-memory mock with the same shapes (`src/voice_agent/backend/mock.py`), so the field names below are what the agent already codes against. If you change one, update this doc in the same PR.

All endpoints follow `backend/docs/README.md`: `/api/v1`, envelope, ULIDs, pagination, `X-Request-Id`.

---

## 1. Service account & role

| Item | Proposal |
|---|---|
| Role | New `voice_agent` role in `config/rbac.php` (label "Voice Agent (service)") |
| User | `voice.agent@gurunanak.test`, created by `RolePermissionSeeder`/`DemoUserSeeder`, role `voice_agent` |
| Token | Sanctum token with `device_name: "voice-agent"`. **Needs no expiry or a long one.** `SANCTUM_EXPIRATION` defaults to 7 days, so either issue this token with an explicit far `expires_at`, or add an artisan command `voice-agent:token` that rotates it |
| Audit | Every agent action is then audited with actor = Voice Agent. `X-Request-Id` = agent session id |

Permissions for `voice_agent`:

```
patients.view  patients.create
appointments.view  appointments.create  appointments.update  appointments.cancel
doctors.view                     (new)
feedback.create                  (new)
```

## 2. Calls (the agent owns VoIP)

**Changed 2026-11-29:** the voice agent is itself the phone line (SIP extension on the hospital's Asterisk PBX). The backend needs **no telephony provider, no provider webhooks and no stream URLs.** It needs:

| Piece | Notes |
|---|---|
| `POST /api/v1/voice/webhooks` | Receives agent events for every call (inbound and outbound), see [webhooks.md](webhooks.md). Use them to keep a call log (`voice_calls` table: `session_id`, `reference`, `direction`, `purpose`, `caller_id`/`patient_phone`, `patient_id`, `appointment_ids`, `feedback_id`, `outcome`, `summary`, `duration_secs`, timestamps). Auditable |
| Survey scheduler | Queued job: completed appointments 24–72 h old, patient consented to calls, not surveyed before, 10:00–19:00 EAT (Africa/Nairobi), max 3 attempts. Each attempt calls the agent's **`POST /v1/calls`** (`purpose: survey`, `appointment_id`, `patient_phone`, `language`, `reference` = your attempt id). Retry on `no_answer` / `busy`. **Needs the queue `worker` + `scheduler` processes back in the Procfile** |
| Config | `services.voice_agent.url`, `.api_key` (= agent `AGENT_API_KEY`), `.webhook_secret` (= agent `VOICE_WEBHOOK_SECRET`) |

## 3. Endpoints the agent calls

### Patients

**GET `/api/v1/patients?phone=+254712000003`**: exact match on E.164 phone. A family can share one phone, so this can return several patients.

```json
"data": [
  { "id": "01jdq5…", "name": "Amina Wanjiku", "phone": "+254712000003", "date_of_birth": "1985-04-12",
    "gender": "female", "preferred_language": "sw", "voice_calls_consent": true }
]
```

The agent verifies identity by asking for date of birth (or full name when there are several matches) before revealing or changing anything.

**POST `/api/v1/patients`**: minimal registration for new callers.

| Field | Rules |
|---|---|
| `name` | required |
| `phone` | required, E.164 |
| `date_of_birth` | required, date |
| `gender` | optional |
| `preferred_language` | optional `en`\|`sw` |
| `source` | `voice_agent` |

### Doctors & availability

**GET `/api/v1/departments`**: `[{ "id", "name" }]`. The agent maps "skin doctor" to Dermatology.

**GET `/api/v1/doctors?department_id=&search=`**

```json
"data": [ { "id": "01jd…", "name": "Dr. Asha Kaur", "department": { "id": "01jd…", "name": "General Medicine" }, "languages": ["en","sw"] } ]
```

**GET `/api/v1/doctors/{id}/slots?from=2026-12-01&to=2026-12-03`**: free slots only.

```json
"data": [ { "start_at": "2026-12-02T10:30:00+03:00", "end_at": "2026-12-02T10:45:00+03:00" } ]
```

### Appointments

**POST `/api/v1/appointments/holds`**: reserve a slot while the patient confirms.

| Field | Rules |
|---|---|
| `doctor_id` | required |
| `start_at` | required, must be a free slot |

**201** → `{ "id": "01jd…", "expires_at": "…+5 min" }` · **409** slot taken.

**POST `/api/v1/appointments`**

| Field | Rules |
|---|---|
| `hold_id` | required (the hold must belong to this caller and not be expired) |
| `patient_id` | required |
| `reason` | optional, ≤ 500 (patient's words, summarised) |
| `source` | `voice_agent` |
| `call_id` | optional, backend `calls` ULID |

**201** → appointment object · **409** hold expired / slot taken · **422** validation.

Appointment object (used by every appointment endpoint):

```json
{
  "id": "01jdr5…",
  "patient": { "id": "01jdq5…", "name": "Amina Wanjiku" },
  "doctor": { "id": "01jd…", "name": "Dr. Asha Kaur" },
  "department": { "id": "01jd…", "name": "General Medicine" },
  "start_at": "2026-12-02T10:30:00+03:00",
  "end_at": "2026-12-02T10:45:00+03:00",
  "status": "booked",
  "source": "voice_agent",
  "reason": "Follow-up for fever"
}
```

`status`: `booked` \| `checked_in` \| `completed` \| `cancelled` \| `no_show`.

**GET `/api/v1/appointments?patient_id=&status=booked&from=today`**: upcoming appointments, for reschedule and cancel.

**PATCH `/api/v1/appointments/{id}`**: reschedule: `{ "hold_id": "…" }` (new slot from a hold).

**POST `/api/v1/appointments/{id}/cancel`**: `{ "reason": "…" }`.

**GET `/api/v1/appointments/{id}`**: used at the start of a survey call (doctor, date) when the session `context` is missing.

### Feedback (survey)

**POST `/api/v1/appointments/{id}/feedback`**: one per appointment. A second attempt returns **409**.

| Field | Type | Rules |
|---|---|---|
| `overall_rating` | int | required, 1–5 |
| `doctor_rating` | int \| null | 1–5 |
| `wait_time_rating` | int \| null | 1–5 |
| `cleanliness_rating` | int \| null | 1–5 |
| `comment` | string \| null | ≤ 2000, patient's own words (transcribed) |
| `health_concern` | bool | patient says condition is worse / not improving |
| `channel` | string | `voice` |
| `call_id` | string \| null | |
| `language` | string | `en`\|`sw` |

**201** → `{ "id": "01jdr6…", … }`. The backend may also escalate on its own rules. The agent additionally sends `escalation.raised` for ratings ≤ 2, complaints and health concerns.

## 4. Kenya locale (please check on the backend side)

- Patient phone numbers must be stored as E.164 `+254…`. Today the backend demo data (`DemoUserSeeder`) and docs use Indian `+91…` numbers. Kenyan test numbers would exercise the real format (`+2547XXXXXXXX` / `+2541XXXXXXXX`).
- `config/app.php` uses timezone `UTC`, which is fine for storage. Slot times in API responses should carry the offset (`+03:00`), or the agent will read times out wrongly.
- Calling hours, survey timing and "today" are Africa/Nairobi (EAT, UTC+3, no daylight saving).

## 5. Error handling the agent relies on

- `409` for slot conflicts (hold or book) → the agent offers the next free slot.
- `422` → the agent re-asks the specific field.
- `401` → agent alerts ops (token expired). The caller hears "please call back shortly" and is offered a transfer.
- `429` → agent backs off. Please exempt the `voice_agent` role from the default `throttle:api` limit, or give it a higher one: one call makes about 5–10 requests.
