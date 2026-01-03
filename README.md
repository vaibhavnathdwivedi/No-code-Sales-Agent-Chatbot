# Salesbot Platform

Admin-controlled AI Sales Chatbot Platform built with Django.

## Overview

This project is a multi-phase internal admin tool and public widget platform for configuring and deploying sales chatbots for different businesses.

### Tech Stack
- Python 3.10+
- Django 5.x
- SQLite (development; portable to PostgreSQL)
- HTML5, CSS3, Vanilla JavaScript (Django templates)

## Phase 1 – Internal Admin Tool

Phase 1 delivers:
- Staff login and logout
- Admin dashboard with counts of Businesses and BotConfigs
- CRUD for Businesses and BotConfigs
- Internal test console per BotConfig using a local heuristic AI placeholder

### Getting Started (Development)

```bash
# From the repository root
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\\Scripts\\activate

pip install -r requirements.txt

cd salesbot_platform
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Then visit:
- `http://127.0.0.1:8000/login/` to log in with your staff/superuser account.
- `http://127.0.0.1:8000/` for the dashboard.

### Environment Variables

These environment variables are supported (optional):
- `DJANGO_SECRET_KEY` – overrides the default dev secret key.
- `DJANGO_DEBUG` – set to `0` to turn off DEBUG (default is `1`).
- `DJANGO_ALLOWED_HOSTS` – comma-separated hostnames when DEBUG is off.

Later phases introduce the public widget, lead capture, analytics, and a pluggable AI adapter suitable for Gemini.

## Phase 2 – Rules and Safe Behavior

Phase 2 extends bots with:
- Structured negotiation configuration (style, min price, max discount, allow/deny negotiation).
- Policy notes and objection handling text that the bot respects.
- A more rule-based AI placeholder that:
  - Detects price-related questions and common objections.
  - Uses the configured base/min price and max discount to talk about price without over-promising.
  - Avoids promising anything listed in policy notes and surfaces them as guardrails.
- A status workflow for bots (draft, testing, approved, disabled) with buttons on the bot detail page.

## Phase 3 – Public Widget & Leads

Phase 3 introduces the public website widget and lead capture:
- Each approved bot exposes an embed snippet on its detail page:
  - `<script src="https://YOUR_DOMAIN/static/js/widget.js" data-bot-id="PUBLIC_ID"></script>`
- The widget renders a floating chat bubble and window on client websites.
- Public APIs:
  - `POST /api/widget/chat/` – send a message, returns `session_key` and messages.
  - `POST /api/widget/lead/` – submit contact details for the current session.
- Conversations are stored as `WidgetSession` and `WidgetMessage` rows, and leads as `Lead`.

## Phase 4 – Analytics & AI Adapter

Phase 4 makes the platform observable and ready for a real LLM:
- Analytics dashboard at `/analytics/`:
  - Global widget session and lead counts (all time, last 7, last 30 days).
  - Per-bot table with sessions, leads, average messages per session, conversion %, and AI error counts.
- Lead management UI:
  - `/bots/<id>/leads/` – list leads for a bot.
  - `/leads/<id>/` – view/edit notes for a lead and see the chat transcript.
- AI error tracking via `AiErrorEvent` with visibility on the analytics page.
- AI adapter refactor in `core/services/ai_service.py`:
  - `build_system_prompt(bot_config)` – prepares instructions for an LLM.
  - `build_conversation_context(messages)` – serializes recent chat history.
  - `call_llm(system_prompt, conversation_context, user_message, bot_config, conversation_messages)` – stub that currently calls a local rule-based generator but is the hook for integrating Gemini 1.5 Flash or another LLM.
  - `generate_bot_reply(...)` – main entry used by views; builds prompts/context and delegates to `call_llm`.
