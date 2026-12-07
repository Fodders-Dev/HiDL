# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

- **Primary audience:** Wide public audience — couples managing a shared household («Наш дом»), freelancers, and tutors/independent educators.
- **Secondary scoped role:** Students in the dedicated `student` profile mode linked with **Fodder's Desk**, focused on lessons, homework deadlines, study sessions, rest, and wellness while hiding adult household/kitchen/finance controls.

## Product Purpose

HiDL (HiDL v2 Life OS) is a personal and shared-household assistant living inside Telegram, with planned Telegram Mini App and web surfaces. It turns messy daily voice notes, chat messages, and photos into structured tasks, realistic day plans, shared kitchen/pantry/shopping workflows, nutrition logs, home memory records, and supportive daily habits. Success means the user finishes real-life tasks calmly without micromanagement, manual form fatigue, or losing track of what is at home or due next.

## Positioning

A human-toned **"day producer"** (женский род, without corporate jargon or nagging pushiness) that plans around real life rather than idealistic slots: it protects a 45-minute morning wake-up routine, schedules errands/shops/post offices only during real business hours (`10:00–20:00`), decomposes material-less repairs into a 15-minute diagnostic and shopping-list first step, and connects all life domains (Fridge ↔ Recipes ↔ 3-day Meal Plan ↔ КБЖУ ↔ Day Agent ↔ Наш дом ↔ Память дома ↔ Гардероб ↔ Calendar/Desk/MCP) from a single natural-language inbox.

## Operating Context

- **Core channel:** Telegram bot (`@HiDL_bot` on Python 3.12+, `aiogram v3`, SQLite WAL, `APScheduler`), deployed on VPS `rodnya` (`hidl.service` + `hidl-mcp.service`).
- **Web surfaces:** Planned Telegram Mini App and web pages, alongside existing MCP 2.0 OAuth 2.1 HTML flows (`mcp_server/oauth.py`).
- **Core workflows & rituals:**
  - Natural voice, text, and photo/album Inbox (`/diary`) with 1-tap inline edit and Undo.
  - `/today` daily dashboard and `/agent` time-blocked schedule with 2-minute start playbooks and cultural concierge.
  - `/evening` 1-minute day checkout with non-destructive read-only tomorrow preview and rollover; `/week` 7-day summary with Sunday check-in.
  - `/pantry`, recipes, 3-day meal plan, КБЖУ diary & nutrition labels, Xiaomi scale parsing, `/wardrobe`, and `/vault` («Память дома»).
  - Household collaboration («Наш дом»), Google Calendar two-way sync, Fodder's Desk (`/desk`) lesson/homework webhooks, and remote MCP 2.0 tools.

## Capabilities and Constraints

- **Confirmed capabilities:** Mixed-intent Russian NLP & vision Inbox, Smart Day Agent Producer v2 (`morning_routine` 45m buffer, priority/dedup, realistic windows, conversational edits/cancellations), expired pantry triage, 3-day meal planning, macro & personal food label tracking, wardrobe photo outfits, household-shared vs personal-only vault storage, sick/pause recovery, Pulse & Karma, Expenses/Bills, MCP 2.0 tools.
- **Technical & UX constraints:**
  - Strict `user_id == owner_id` isolation across UI, SQL, and MCP; `health_doc` vault items strictly forced to `personal`.
  - `student` mode strictly hides adult household, pantry/cooking, finance, and КБЖУ surfaces.
  - Telegram message safety limit (`<= 4096` chars HTML-safe clamping) and mobile-scannable `<= 2` buttons per row on inline keyboards without CSS label clipping.
  - Public-product readiness: no owner-hardcoded assumptions in product behavior or copy.
- **Confirmed Russian product terminology:** «Агент дня», «План на день», «Наш дом», «Холодильник», «КБЖУ», «Пульс дня», «Карма», «Память дома», «Гардероб», «Кафе фокуса».
- **Deliberately undecided:** Frontend stack/framework for future Telegram Mini App and web surfaces, public pricing/monetization model, and public landing/acquisition copy.

## Brand Commitments

- **Name:** HiDL (HiDL v2 Life OS).
- **Voice & tone:** Warm, practical, supportive Russian in feminine grammatical voice (`женский род`), anti-paralysis micro-steps instead of guilt or nagging, zero bureaucratic/corporate phrasing, zero fake placeholder tasks.
- **Existing brand asset:** HiDL bot/project logo referenced in `README.md`.

## Evidence on Hand

- Working production Telegram bot (`@HiDL_bot`) and MCP 2.0 server (`https://hidl.fodders.ru`).
- 313 passing automated unit/integration tests (`tests/test_*.py`), smoke suite (`tests/smoke.py`), OOUX/Breadboard specification (`docs/hidl-object-map.md`), and module architecture (`docs/architecture.md`).
- **Explicit absences (never fabricate):** No published pricing tiers, external customer testimonials, case studies, press coverage, or third-party benchmark claims exist yet.

## Product Principles

1. **Capture once, connect everywhere:** One voice message, photo, or chat line updates the right life domain and syncs immediately with Day Agent, Pantry, and Today.
2. **Respect real life over robotic slots:** Honor morning wake-up time, real-world business hours, and missing prerequisites rather than packing arbitrary time blocks.
3. **One obvious next step (Anti-paralysis):** Always surface a 2-minute entry step and concrete breakdown rather than walls of competing choices or shame.
4. **Privacy by default, sharing by choice:** Household sharing («Наш дом») is explicit per domain, while medical records (`health_doc`), personal diary, and Day Agent remain strictly private to the owner.
5. **Delete-first simplicity:** Strip legacy duplicates, filler states (`0/0`), and bureaucratic copy before adding new controls.

## Accessibility & Inclusion

- Scannable mobile Telegram layout (`<= 2` inline buttons per row so Russian labels fit cleanly without multi-line wrap or clipping).
- Built-in gentle/ADHD focus accommodation (`adhd` щадящий режим with capped lists and micro-starts) and zero-shame recovery mechanics (24h sick-day freeze, gentle streaks, instant Undo).
