# What the voice agent uses from the backend, and what is still missing

Status: **Agreed endpoints in use**, plus a **short list of asks** for the backend team · Checked against `backend@79390ae`

Vinita now calls the backend's **real** patient, scheduling and appointment endpoints (`src/voice_agent/backend/client.py`). They follow `backend/docs/README.md`: `/api/v1`, the envelope, ULIDs, and `X-Request-Id` = the agent's call session id, so one call's actions appear together in `GET /api/v1/audit-logs?request_id=<session_id>`. The in-memory stand-in (`backend/mock.py`, `BACKEND_MODE=mock`) behaves the same way, for tests and local work.

---

## 1. Endpoints Vinita uses (no change needed)

| Vinita does | Endpoint | Fields she relies on |
|---|---|---|
| Identify the caller | `GET /patients?q=0712345678&per_page=20` | Keeps only exact phone matches (stored `2547…`). A family can share a phone, so she then confirms date of birth or name |
| Register a new caller | `POST /patients` {first_name, last_name, phone, date_of_birth, source: `staff`} | Creates a **provisional** record (KYC at reception). `409` duplicate → she loads `existing_patient_id` |
| Doctors and clinics | `GET /departments?active_only=1`, `GET /practitioners?active_only=1` | `slug`, `name`; practitioner `id`, `name`, `specialty`, `department` |
| Free times | `GET /availability?practitioner=` or `?department=`, `date_from`, `date_to` (7 days) | `days[].slots[].start/end/remaining` |
| Book | `POST /appointments` {patient_id, practitioner **or** department, start_at, visit_type: `new`, reason, staff_notes} | `reference`, `status.value` (`pending` / `pending_payment` / `approved`), `fee`. `409` → she offers other times |
| Find upcoming visits | `GET /appointments?patient=&status=pending_payment,pending,approved&from=<today EAT>` | |
| Reschedule | `POST /appointments/{id}/reschedule` {start_at, practitioner?, reason} | `409` → other times |
| Cancel | `POST /appointments/{id}/cancel` {reason} | She asks the caller why. Default reason: "Cancelled by the patient over the phone" |
| Survey: the visit | `GET /appointments/{id}` | patient name, practitioner/department, start_at |
| Console survey picker | `GET /appointments?status=completed&from=<today-14>&to=<today>&direction=desc` | |

What she says depends on the booking's status: `pending` → *"your request is received, the hospital will confirm"*; `pending_payment` → *"you'll get an M-Pesa prompt to pay KES …"*; `approved` → *"confirmed, arrive 15 minutes early"*. She always gives the booking reference.

`staff_notes` on every booking says it was made by Vinita over the phone, with the call id.

## 2. Asks for the backend team

### a. Service account: **done** in `backend@6f6e0e1`

The backend added the `AI Booking Agent` account (role `ai_agent`) with a long-lived token. An admin generates it under **Settings → AI agent** (`POST /api/v1/settings/ai-agent/token`, see `backend/docs/ai-agent.md`). Put the token in the agent's `.env` as `BACKEND_TOKEN`, with `BACKEND_MODE=http` and `BACKEND_URL=https://nanak-api.techlup.co.ke`. The role covers everything in section 1. A `401` means the token was rotated, revoked or has expired.

### b. Booking channel: **done** in `backend@6f6e0e1`

Bookings made with the agent token get `channel: "ai_agent"`, and new callers get `source: "ai_agent"`. Staff can filter them with `GET /appointments?channel=ai_agent`.

### c. Post-visit survey answers (needed for surveys)

There's no feedback endpoint yet. Vinita already sends the answers in the **`session.ended` webhook** (`data.survey`, see [webhooks.md](webhooks.md)), so nothing is lost. A proper endpoint is still better:

**POST `/api/v1/appointments/{id}/feedback`**: one per appointment, so a second attempt returns `409`.

| Field | Type | Rules |
|---|---|---|
| `overall_rating` | int | required, 1–5 |
| `doctor_rating`, `wait_time_rating`, `cleanliness_rating` | int \| null | 1–5 |
| `comment` | string \| null | ≤ 2000, the patient's words |
| `health_concern` | bool | patient says they are not improving |
| `channel` | string | `voice` |
| `call_id` | string \| null | agent session id |
| `language` | string | `en` \| `sw` |

Vinita detects automatically when the endpoint exists. Until then she uses the webhook.

### d. Discharge follow-ups

When a visit is checked out (by `POST /visits/{id}/checkout` or the reception card scan `POST /visits/checkout/scan`, both in `CheckOutVisit`), call the agent's `POST /v1/followups`. Send the patient's name, phone and email, the visit, and `follow_up` / `patient_advice` / `medications` from the signed consultation notes, plus the next appointment if one exists. See [followups.md](followups.md). Send only for patients who agreed to be contacted. Store the returned `id` and tracking ids on the visit.

### e. Receiving call events and scheduling surveys

| Piece | Notes |
|---|---|
| `POST /api/v1/voice/webhooks` | Every call's events (inbound and outbound), signed with HMAC, see [webhooks.md](webhooks.md). Use them for a call log (`voice_calls`) and to store survey answers |
| Survey scheduler | Queued job: completed appointments 24–72 h old, patient consented to calls, not surveyed before, 10:00–19:00 EAT, max 3 attempts. Each attempt calls the agent's `POST /v1/calls` (`purpose: survey`, `appointment_id`, `patient_phone`, `language`, `reference`). Needs the queue `worker` + `scheduler` processes in the Procfile |
| Config | `services.voice_agent.url`, `.api_key` (= agent `AGENT_API_KEY`), `.webhook_secret` (= agent `VOICE_WEBHOOK_SECRET`) |

## 3. Error handling Vinita relies on

- `409` on booking or reschedule → she offers other times.
- `422` → she re-asks the specific detail, or explains the hospital's message (e.g. the cancellation cutoff).
- `401` → token problem: she can't book, tells the caller reception can help, and ops should check `BACKEND_TOKEN`.
- `429` → she backs off.
