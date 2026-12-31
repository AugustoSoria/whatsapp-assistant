# AI WhatsApp receptionist for a dental clinic

An assistant that answers patients on WhatsApp around the clock. It answers questions from the clinic's own documents, books and cancels appointments, hands a conversation to a person when needed, and replies in English or Spanish. Staff see every conversation in a web panel and can reply from it.

**Live demo:** https://d183dzi5t1m0qa.cloudfront.net. You can try the chat and the staff panel without signing up.

Quillwater Dental (Austin, Texas) is a fictional clinic. Its prices, people and phone numbers are made up.

![Booking an appointment in the web chat](docs/screenshots/booking.png)

## The problem

A small clinic gets the same questions all day: prices, opening hours, insurance, "can I come on Tuesday?". Messages that arrive after hours or while the front desk is busy go unanswered, and some of those patients book somewhere else.

## What the assistant does

- **Answers from the clinic's documents.** It covers prices, hours, insurance and policies. When the answer isn't in the documents, it says so and offers a person instead of making something up.
- **Books and cancels appointments.** It checks real availability and asks the patient to confirm before booking. The database itself rules out double bookings.
- **Hands over to a person.** Patients can ask for the team at any time. The assistant then steps back until staff reactivate it from the panel.
- **Replies in the patient's language.** It detects English or Spanish from each message. Voice notes and images get a polite text-only notice.
- **Gives staff a panel.** It shows conversations, handovers waiting for a reply, appointments and contacts. Staff replies reach the patient on WhatsApp.

| Spanish | Staff panel: a handover answered by the team |
|---|---|
| ![Spanish conversation](docs/screenshots/spanish.png) | ![Staff panel](docs/screenshots/panel-handover.png) |

| Appointments in the panel | On a phone |
|---|---|
| ![Appointments](docs/screenshots/panel-appointments.png) | <img src="docs/screenshots/phone.png" width="260" alt="Chat on a phone"> |

## How it works

```mermaid
flowchart LR
    P([Patient on WhatsApp]) --> META[Meta WhatsApp Cloud API]
    P --> TW[Twilio WhatsApp]
    V([Visitor in the browser]) --> WEB[React chat]

    subgraph Server [FastAPI, one process]
        HOOK[Webhooks<br/>signature check, deduplication]
        API[Chat and panel API]
        Q[(SQLite<br/>messages = work queue,<br/>appointments, contacts)]
        W[Worker]
        A[Assistant<br/>tool loop]
        KB[Hybrid search<br/>embeddings + BM25]
    end

    META --> HOOK
    TW --> HOOK
    WEB --> API
    HOOK --> Q
    API --> Q
    Q --> W --> A
    A <--> KB
    A <--> LLM[Groq<br/>gpt-oss-120b]
    A -- tools --> Q
    W -- reply --> META
    W -- reply --> TW
    W -- reply --> API
    STAFF([Clinic staff]) --> PANEL[Staff panel] --> API
```

1. A message comes in through a webhook (Meta or Twilio) or the web chat. The server checks the signature and drops duplicate deliveries. It then saves the message and answers the webhook straight away.
2. A worker picks up pending messages in the order they arrived.
3. The assistant searches the clinic's documents and sends the model the relevant sections, the recent history and the patient's upcoming appointments. It then lets the model call tools: `check_availability`, `propose_appointment`, `list_my_appointments`, `propose_cancellation`, `confirm_pending_action`, `save_contact` and `request_human`.
4. The reply goes back through the same channel, and delivery receipts update its status in the panel.

### Design decisions

- **The model never confirms a booking on its own.** Booking takes two steps: the assistant proposes, and only a newer message from the patient can confirm. The confirmation text ("✅ Booked: …") is built by the server from the database, so the date and time the patient reads are always the ones stored.
- **Double bookings are impossible at the database level.** Each appointment takes one row per 30-minute slot, under a unique constraint on dentist and time. If two patients try to book the same slot at once, the second booking fails cleanly and the assistant offers other times.
- **The server decides which conversation a tool acts on.** The model can't see or change another patient's appointments by passing an id.
- **Hybrid search, small enough for a 2 GB server.** It combines multilingual-e5-small on ONNX Runtime with BM25, merged with reciprocal rank fusion. Each document section is one chunk, and opening hours and contact details always go with the question.
- **A public demo needs limits.** Each IP and session can only send so many messages per minute and per hour. A daily cap on model tokens shows patients a polite notice instead of an error. Web conversations are deleted after 24 hours of inactivity, and the demo data is refreshed every day.
- **Privacy in the panel.** Visitors see the fictional data plus their own chat. Real WhatsApp conversations are only visible after the admin login. The admin password is stored only as a scrypt hash, and admin sessions are kept on the server.

## Tech stack

- **Backend:** Python 3.14, FastAPI, SQLAlchemy 2, SQLite (WAL), Groq (`openai/gpt-oss-120b`), ONNX Runtime, Twilio SDK.
- **Frontend:** React 19, TypeScript, Vite, Tailwind CSS 4, TanStack Query.
- **Channels:** WhatsApp Cloud API (Meta) and WhatsApp through Twilio.
- **Deployment:** Docker on AWS EC2 behind CloudFront (HTTPS), secrets in SSM Parameter Store, infrastructure in CloudFormation.

## Quality

- **218 backend tests.**
  - Webhooks: signatures and duplicates.
  - Booking rules and concurrent bookings.
  - Confirmation flow, handover, panel permissions, rate limits and database migrations.
  - The critical tests were checked with mutation testing: the code was broken on purpose to make sure the tests fail.
- **5 frontend tests** with Vitest.
- **An evaluation against the real model.**
  - 19 questions, for the right answer, the right language and no made-up facts.
  - 8 multi-turn scenarios, in English and Spanish: booking, cancelling, rescheduling, handover. Each scenario then checks the database, not just the reply text.

## Run it locally

You need Python 3.14, Node.js 24 and a free [Groq API key](https://console.groq.com/keys). The commands below are for the Windows Command Prompt.

```bat
git clone https://github.com/AugustoSoria/whatsapp-assistant.git
cd whatsapp-assistant
copy .env.example .env
```

Put your `GROQ_API_KEY` in `.env`. The WhatsApp and Twilio settings can stay empty: the web chat works without them.

```bat
cd frontend
npm ci
npm run build
cd ..\backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\uvicorn app.main:app --port 8000
```

Open http://localhost:8000. The first start downloads the embedding model (about 120 MB) and takes a minute.

To turn on the panel's admin login, generate the `.env` line with `.venv\Scripts\python -m app.cli hash-password`.

**Tests and evaluation**

```bat
cd backend
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
.venv\Scripts\python -m eval.run
.venv\Scripts\python -m eval.scenarios
cd ..\frontend
npm test
```

`eval.run` and `eval.scenarios` call the real model and use your Groq quota. `eval.run --search` checks only the search, with no API key.

**With Docker:** `docker compose up --build`, then open http://localhost:8080.

### Connecting WhatsApp

- **Twilio (quickest):** fill in the `TWILIO_*` settings. In the Twilio Sandbox, set "When a message comes in" to `https://<your-domain>/webhooks/twilio`. `TWILIO_WEBHOOK_URL` must be that exact URL, because Twilio's signature is checked against it.
- **Meta WhatsApp Cloud API:** fill in the `WHATSAPP_*` settings and set the webhook to `https://<your-domain>/webhooks/whatsapp`, with the same verify token.

For local testing, any HTTPS tunnel to port 8000 works, such as cloudflared or ngrok.

## Deployment

The live demo runs on a small EC2 instance shared with another project, behind its own CloudFront distribution:

- [infra/cloudformation.yml](infra/cloudformation.yml) opens the app's port only to CloudFront, lets the instance read the app's secrets from SSM and creates the HTTPS distribution.
- [infra/push_env.py](infra/push_env.py) stores the production `.env` in SSM as a SecureString, so it never sits in the repository or in a command line.
- [infra/setup.sh](infra/setup.sh) installs or updates the app as a systemd service running `docker compose`. It is run through SSM Session Manager, with no SSH.

## Not included (on purpose)

Payments, voice note transcription, template reminders, Google Calendar sync, multiple businesses and bulk messaging. Each can be added on top of the same design.
