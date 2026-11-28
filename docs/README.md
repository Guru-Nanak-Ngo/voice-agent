# Guru Nanak HMS: Voice Agent Service Documentation

The voice agent is a **Python service that the backend uses**. The backend owns VoIP (phone numbers, the telephony provider account, call records, when to call). The voice agent owns the conversation: it listens to the call audio, talks to the patient, and uses the backend API to book appointments and save survey answers.

**Backend developers: start here.** These docs are the contract between the two services, in the same way `backend/docs/` is the contract we follow.

| Doc | What it covers | Who implements |
|---|---|---|
| [architecture.md](architecture.md) | Who does what, inbound and outbound call sequences, provider setup | both |
| [agent-api.md](agent-api.md) | HTTP + WebSocket API **exposed by the voice agent**, which the backend calls | voice agent |
| [webhooks.md](webhooks.md) | Events the agent **sends to the backend** (call started/ended, transfer, escalation), with signing | backend receives |
| [backend-requirements.md](backend-requirements.md) | REST endpoints, role and permissions the agent **needs from the backend** | backend |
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
| Agent API (`/v1/sessions`, media WebSocket) | **Draft**: scaffolded in `src/voice_agent/api/` |
| Webhooks | **Draft**: signer implemented, events defined |
| Backend endpoints for the agent | **Proposed**: none exist in backend yet (checked `backend@fa281a8`) |
| Booking & survey conversation | Scaffolded on mock backend |
