# Guru Nanak HMS: Voice Agent Service Documentation

The voice agent, **Vinita**, is a **Python service that owns the hospital's AI phone line**. She is a SIP extension on the hospital's Asterisk PBX: she answers patients' calls, places outbound calls (such as post-visit surveys) when the backend asks, talks to the patient, and uses the backend API to book appointments and save survey answers. The backend decides *who to call and when*, and keeps the records.

**Backend developers: start here.** These docs are the contract between the two services, in the same way `backend/docs/` is the contract we follow.

| Doc | What it covers | Who implements |
|---|---|---|
| [architecture.md](architecture.md) | Who does what, inbound and outbound call sequences, provider setup | both |
| [agent-api.md](agent-api.md) | HTTP + WebSocket API **exposed by the voice agent**, which the backend calls | voice agent |
| [webhooks.md](webhooks.md) | Events the agent **sends to the backend** (call started/ended, transfer, escalation), with signing | backend receives |
| [backend-requirements.md](backend-requirements.md) | REST endpoints, role and permissions the agent **needs from the backend** | backend |
| [followups.md](followups.md) | Discharge follow-up email + SMS (`POST /v1/followups`, Pingram) | backend calls on checkout |
| [call-flows.md](call-flows.md) | What the agent says and does in the booking and survey calls | voice agent |
| [research.md](research.md) | Background research and design decisions | — |

## Conventions (same as the backend)

The agent API deliberately mirrors `backend/docs/README.md`, so one client style works for both services:

- Base path `/v1`, JSON only.
- Every response uses the backend envelope: `{ "success", "message", "data", "meta", "errors" }`.
- Error status codes follow the backend table: 401, 403, 404, 405, 422, 429, 500.
- `X-Request-Id` is accepted and echoed. Per call, the agent uses the **session id** as `X-Request-Id` on every backend request, so one call's actions appear together in `GET /api/v1/audit-logs?request_id=<session_id>`.
- IDs: backend records are referenced by their ULID (lowercase, 26 characters). Agent sessions use ids of the form `vs_<ulid>`.
- Timestamps are ISO-8601 with offset. Phone numbers are E.164 (`+254712000003`). The hospital is in Nairobi, Kenya, so times shown to patients are East Africa Time (UTC+3).

## Change process

- A contract change (new field, new event, new required endpoint) is a PR to **this** `docs/` folder **first**, then code.
- Breaking changes would ship as `/v2`, but nothing is released yet, so `v1` may still change. Each doc's **Status** line says whether it is a draft or agreed.
- The agent team reads `backend/docs/` before each work session, and the backend team should do the same with these docs.

## Status

| Area | Status |
|---|---|
| Agent API (`POST /v1/calls`, `GET /v1/calls/{id}`) | **Draft**: implemented in `src/voice_agent/api/` |
| Phone line (SIP/WebRTC on Asterisk) | **Working**: extension 100101. Live inbound call passed 2026-11-29: answered in 0.11 s, conversation started 0.38 s after the INVITE, caller understood (PCMU/8000). Live outbound survey call passed 2026-11-29: `POST /v1/calls` → PBX answered in ~1 s (opus/48000/2), callee heard the full greeting. Transfer not yet tested live (no staff extensions configured) |
| Webhooks | **Draft**: signer implemented, events defined |
| Backend endpoints for the agent | **Partly built** in `backend@dd3c4fd` (patients, availability, appointments, fees). Agent client not yet aligned. Still missing: `voice_agent` role, feedback, voice webhooks |
| Booking & survey conversation | Scaffolded on mock backend |
| Discharge follow-ups (`POST /v1/followups`) | **Draft**: live test 2026-11-29: email delivered via Pingram. **Email only** for now: Pingram doesn't support Kenyan numbers (`21612`), so SMS is off (`FOLLOWUP_SMS_ENABLED=false`) |
| Live console (`/console`) | **Working**, display only, styled like the HMS frontend. Tabs: **Inbound**, **Outbound** (call a patient) and **Email** (send a follow-up email, and see every email Vinita sent). **Refresh** reloads everything; **End call** hangs up the selected live call. Opened on the machine running Vinita (localhost), it signs in with `AGENT_API_KEY` from `.env` automatically; from any other machine it asks for the key. Shows: Vinita's state, live soundwaves, caller transcription, Vinita's replies, and her thinking (goals, tools, emergency checks). Off by default (`CONSOLE_ENABLED`) |
