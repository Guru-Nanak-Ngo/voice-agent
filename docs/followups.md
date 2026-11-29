# Discharge follow-up messages (email + SMS)

Status: **Draft** · Added 2026-11-29 · Implemented in `src/voice_agent/followups/`

When a patient is discharged, the backend asks the agent to send them a **follow-up message**. The agent sends an **email** and an **SMS** through [Pingram](https://www.pingram.io) (pingram.io). The message thanks them for their visit and repeats the doctor's follow-up instructions and next appointment. It also tells them to come back if they feel worse and gives the emergency numbers 999 / 112.

- **Nothing medical is generated.** The doctor's `follow_up`, `patient_advice` and `medications` are copied exactly as signed (`final_notes`, see `backend/docs/consultations.md`). The agent writes only the greeting and closing.
- **The SMS is short and private:** greeting, follow-up instruction, next appointment, and "come back / emergency". It leaves out medicines and advice, because phones are often shared. The email has everything.
- **Language:** English or Kiswahili (`language`). Doctors write their notes in English, so the instructions stay in English inside a Kiswahili message.

## Emails Vinita sends after a call

These go through the same Pingram account, as email only:

| After | Email | Sent to |
|---|---|---|
| A booking call that booked, moved or cancelled an appointment | Confirmation: reference, date and time, doctor or clinic, and what the status means (*received, the hospital will confirm* · *pay by M-Pesa* · *confirmed, arrive 15 minutes early* · *cancelled*) | The address the caller spelled and confirmed on the call, else the patient's `email` on record |
| A completed survey call | Thank-you (plus *our team will call you back* if they're not feeling better) | The patient's `email` on record |

- On a booking call, if the patient has **no email on record**, Vinita offers to email the confirmation. She asks the caller to spell the address, reads it back letter by letter, and uses it only after the caller confirms. She doesn't save it to the patient record, because the `ai_agent` role can't update patients.
- With no address, nothing is sent. A failed email never affects the call.
- Settings: `BOOKING_EMAIL_ENABLED`, `SURVEY_EMAIL_ENABLED` (both on by default, and only active when `PINGRAM_API_KEY` is set).
- **Possible duplicates:** the backend also emails patients on booking changes (`App\Notifications\AppointmentUpdate`), but today `MAIL_MAILER=log`, so nothing actually goes out. When the backend's mail goes live, turn one of them off (for example `BOOKING_EMAIL_ENABLED=false`) so patients don't get two.

## When the backend should call it

Once the visit is closed by **either** checkout: `POST /visits/{id}/checkout`, or reception's card scan `POST /visits/checkout/scan` with `confirm: true` (`backend/docs/reception-checkout.md`, added in `backend@79390ae`). Hook it where both meet (`App\Actions\Visits\CheckOutVisit`), so the follow-up goes out exactly once. Check the patient has agreed to be contacted (Kenya Data Protection Act 2019), and that they have an email and/or phone.

To deliver later, pass `send_at`, for example `09:00` the next morning (EAT). Pingram holds the scheduled message, so it isn't lost if the agent restarts. Store the response's `id` and `channels[*].tracking_id` on the visit.

## POST `/v1/followups`

Headers as in [agent-api.md](agent-api.md) (`Authorization: Bearer <AGENT_API_KEY>`).

```json
{
  "visit_id": "01jh0aaaaaaaaaaaaaaaaaaaaa",
  "visit_no": "V-000042",
  "patient": { "id": "01jd…", "first_name": "Wanjiku", "full_name": "Wanjiku Kamau",
               "phone": "254712345678", "email": "wanjiku@example.com" },
  "department": "General OPD",
  "practitioner": "Dr. Asha Kaur",
  "discharged_at": "2026-11-30T11:40:00+03:00",
  "follow_up": "Review in 3 days if not improving.",
  "patient_advice": "Drink plenty of fluids.",
  "medications": [ { "name": "Paracetamol", "dose": "1 g", "route": "oral", "frequency": "three times daily", "duration": "3 days" } ],
  "next_appointment": { "reference": "APT-7K3QX9", "start_at": "2026-12-03T09:00:00+03:00", "with": "Dr. Asha Kaur" },
  "language": "en",
  "channels": ["email", "sms"],
  "send_at": "2026-12-01T09:00:00+03:00"
}
```

| Field | Rules |
|---|---|
| `visit_id` | ULID. **One follow-up per visit** |
| `appointment_id` | ULID, instead of `visit_id` (the console's Email tab uses it). One follow-up per appointment. Leave both out for a one-off email |
| `patient.first_name` | required |
| `patient.phone` | Kenyan mobile in any format (sent as `+2547…`) |
| `patient.email` | email |
| `follow_up`, `patient_advice`, `medications` | optional, from the signed consultation notes. Skip "Not documented" values |
| `next_appointment` | optional: `start_at` (with offset), `reference`, `with` |
| `language` | `en` (default) \| `sw` |
| `channels` | default `["email","sms"]`. A channel without an address is `skipped` |
| `send_at` | optional, with offset. Omitted or in the past means send now |

### Responses

**201** `"Follow-up sent."` / `"Follow-up scheduled."`: at least one channel went out.

```json
{
  "id": "fu_01jh…",
  "visit_id": "01jh0aaaaaaaaaaaaaaaaaaaaa",
  "patient_id": "01jd…",
  "language": "en",
  "send_at": "2026-12-01T09:00:00+03:00",
  "created_at": "2026-11-30T08:40:02+00:00",
  "delivered": true,
  "channels": {
    "email": { "status": "scheduled", "tracking_id": "pgr_…" },
    "sms":   { "status": "failed", "error": "Unsupported country", "error_code": "…" }
  },
  "sms_text": "Hi Wanjiku, thank you for visiting Guru Nanak Hospital. Follow-up: Review in 3 days if not improving. …"
}
```

- `channels.*.status` is one of `sent`, `scheduled`, `failed` (with `error`) or `skipped` (with `reason`).
- **409** `"A follow-up was already sent for this visit."` returns the earlier result. The agent remembers this only until it restarts, so the backend should also skip visits it has already recorded.
- **502** `"The follow-up could not be sent."`: no channel went out. The same `data` is returned, and you may retry later.
- **503**: Pingram isn't configured on the agent (`PINGRAM_API_KEY`).
- **422**: validation, e.g. no email or phone for the requested channels.

## Agent configuration (`.env`)

| Key | Default | |
|---|---|---|
| `PINGRAM_API_KEY` | empty = follow-ups off | Pingram **secret** key `pingram_sk_…` |
| `PINGRAM_BASE_URL` | `https://api.pingram.io` | EU `https://api.eu.pingram.io`, CA `https://api.ca.pingram.io` |
| `PINGRAM_NOTIFICATION_TYPE` | `discharge_followup` | Pingram notification type (shows in its logs) |
| `PINGRAM_EMAIL_FROM_NAME` | `FOLLOWUP_SMS_ENABLED` | `false` | Pingram can't text Kenyan numbers, so SMS is off and returned as `skipped`. Turn it on once a working SMS route exists |
| `HOSPITAL_NAME` | |
| `PINGRAM_EMAIL_FROM_ADDRESS` | Pingram default | needs a verified sender domain in Pingram |
| `PINGRAM_EMAIL_REPLY_TO` | — | e.g. the reception mailbox |
| `PINGRAM_SMS_FROM` | Pingram default | must be a number on the Pingram account |
| `HOSPITAL_NAME` | `Guru Nanak Hospital` | |
| `HOSPITAL_PHONE` | — | "call us on …" in the message |

## Live test (2026-11-29)

- **Email: works.** It was sent and Pingram returned a tracking id. The `Authorization: Bearer pingram_sk_…` header is correct.
- **SMS to Kenya: not supported by Pingram.** A send to `+2547…` returns `400` `"SMS to this country is not supported."` (code `21612`). The agent reports it as `channels.sms.status: "failed"` while the email still goes out, so the request returns 201.

## Open question

**A Kenyan SMS provider.** Options: Pingram adding Kenya, or a Kenyan gateway such as Africa's Talking for the SMS part. Until then follow-ups are **email only**: `FOLLOWUP_SMS_ENABLED=false`, and `channels.sms` comes back as `skipped`. The backend can keep sending `["email","sms"]`, so nothing needs to change on its side when SMS is turned on.
