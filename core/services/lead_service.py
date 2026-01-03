from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Iterable, Optional

import requests
from django.core.mail import send_mail
from django.utils import timezone
from .ai_service import summarize_for_email

from core.models import BotConfig, Lead, WidgetSession, WidgetMessage, WebhookIntegration


AGREE_PATTERNS = re.compile(r"\b(yes|yep|yeah|ok|okay|sure|proceed|confirm|i agree|agreed|sounds good|let's do it|lets do it)\b", re.I)
INTENT_PATTERNS = re.compile(r"\b(i want|i need|i'm looking|im looking|we need|we want|book|buy|enroll|subscribe|sign up|get started|quote|pricing|price|cost)\b", re.I)
NEGOTIATE_PATTERNS = re.compile(r"\b(discount|deal|offer|negotiate|cheaper|best price|lowest)\b", re.I)
PRICE_PAT = re.compile(r"(?<![\d\w])\d{2,}(?:[.,]\d{1,2})?(?![\d\w])")
EMAIL_PAT = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_PAT = re.compile(r"(?:(?:\+\d{1,3}[\s-]?)?(?:\(\d{2,4}\)[\s-]?)?\d[\d\s-]{6,}\d)")
NAME_PAT = re.compile(r"\b(?:my name is|this is|i am|i'm|i am called|i'm called|i am named|i'm named)\s+([A-Za-z][A-Za-z\-']+(?:\s+[A-Za-z][A-Za-z\-']+){0,2})\b", re.I)
PRICE_AGREE_HINTS = re.compile(r"\b(deal|done|take it|buy|subscribe|order|sign me up|book|purchase)\b", re.I)
DISAGREE_PATTERNS = re.compile(r"\b(no|nope|nah|not now|later|can't|cannot|too expensive|not interested|don't want|do not want|pass|leave it|skip)\b", re.I)

# Basic guard to avoid capturing phrases like "offering more than that" as a person name
_NAME_STOPWORDS = {
    "offer", "offering", "more", "than", "that", "deal", "discount", "price", "pricing",
    "buy", "subscribe", "order", "book", "need", "want", "looking", "budget", "cost",
}

def _plausible_name(s: str) -> bool:
    tokens = [t for t in re.split(r"\s+", (s or "").strip()) if t]
    if not tokens or len(tokens) > 3:
        return False
    for t in tokens:
        if len(t) < 2 or t.lower() in _NAME_STOPWORDS:
            return False
    return True


def _to_decimal(val: str) -> Optional[Decimal]:
    try:
        return Decimal(val.replace(",", "."))
    except (InvalidOperation, AttributeError):
        return None


def extract_prices(text: str) -> list[Decimal]:
    prices: list[Decimal] = []
    for m in PRICE_PAT.findall(text or ""):
        # Skip sequences that look like phone numbers (very long integers with no separators)
        digits_only = re.sub(r"\D", "", m)
        if ("." not in m and "," not in m) and len(digits_only) >= 8:
            continue
        d = _to_decimal(m)
        if d is not None:
            prices.append(d)
    return prices


# --- Structured detail extraction helpers ---

_BOARD_KEYWORDS = [
    "CBSE", "ICSE", "IB", "IGCSE", "Cambridge", "NIOS", "State Board", "SSC", "HSC",
    "UP Board", "Maharashtra Board", "GSEB", "WB Board", "Tamil Nadu Board",
]

_SUBJECT_SYNONYMS = {
    "math": "Mathematics",
    "mathematics": "Mathematics",
    "science": "Science",
    "physics": "Physics",
    "chemistry": "Chemistry",
    "biology": "Biology",
    "english": "English",
    "hindi": "Hindi",
    "social science": "Social Science",
    "sst": "Social Science",
    "history": "History",
    "geography": "Geography",
    "civics": "Civics",
    "computer": "Computer",
    "computer science": "Computer Science",
    "economics": "Economics",
    "accountancy": "Accountancy",
    "accounts": "Accountancy",
    "commerce": "Commerce",
}

_PARENT_TOKENS = ["parent", "father", "mother", "guardian"]


def _roman_to_int(token: str) -> Optional[int]:
    token = (token or "").strip().upper()
    roman_map = {"I": 1, "V": 5, "X": 10}
    if not token or any(ch not in roman_map for ch in token):
        return None
    total = 0
    prev = 0
    for ch in reversed(token):
        val = roman_map[ch]
        if val < prev:
            total -= val
        else:
            total += val
            prev = val
    # Keep within reasonable school class range
    return total if 1 <= total <= 12 else None


def extract_student_class(text: str) -> Optional[str]:
    t = (text or "").strip()
    # Patterns: class 9, grade 9, std 9, 9th, IX, ixth
    m = re.search(r"\b(?:class|grade|std|standard)\s*(\d{1,2}|[ivxIVX]{1,4})(?:th)?\b", t)
    if not m:
        m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\b", t)
    if not m:
        m = re.search(r"\b([ivxIVX]{1,4})(?:st|nd|rd|th)?\b", t)
    if m:
        tok = m.group(1)
        if tok.isdigit():
            try:
                n = int(tok)
                if 1 <= n <= 12:
                    return str(n)
            except Exception:
                pass
        else:
            n = _roman_to_int(tok)
            if n is not None:
                return str(n)
    return None


def extract_board(text: str) -> Optional[str]:
    t = (text or "").lower()
    for kw in _BOARD_KEYWORDS:
        if kw.lower() in t:
            return kw
    # Common phrasing like "state board"
    m = re.search(r"\b([a-zA-Z]+)\s+board\b", t)
    if m:
        cand = (m.group(0) or "").strip()
        return cand.title()
    return None


def extract_subjects(text: str) -> list[str]:
    t = (text or "").lower()
    found: list[str] = []
    # Direct subject mentions
    for key, norm in _SUBJECT_SYNONYMS.items():
        if re.search(rf"(?<![a-z]){re.escape(key)}(?![a-z])", t):
            if norm not in found:
                found.append(norm)
    # After "subjects" keyword, capture a small list
    m = re.search(r"subjects?\s*[:\-]?\s*([a-z,\s&]+)", t)
    if m:
        chunk = m.group(1)
        for part in re.split(r"[,&]", chunk):
            label = part.strip().lower()
            if not label:
                continue
            norm = _SUBJECT_SYNONYMS.get(label, label.title())
            if norm not in found:
                found.append(norm)
    return found


def extract_location(text: str) -> Optional[str]:
    t = (text or "").strip()
    # Patterns: in/at <location>
    m = re.search(r"\b(?:in|at)\s+([A-Za-z][A-Za-z\s]{2,40})\b", t)
    if m:
        loc = m.group(1).strip()
        # Heuristic guard: must not contain keywords unrelated to places
        if not re.search(r"\b(price|deal|class|board|subject|email)\b", loc, re.I):
            return " ".join(loc.split())
    # Explicit label
    m2 = re.search(r"\blocation\s*(?:is|:)\s*([A-Za-z][A-Za-z\s]{2,40})\b", t, re.I)
    if m2:
        return " ".join(m2.group(1).split())
    return None


def _detect_parent_role(text: str) -> Optional[str]:
    t = (text or "").lower()
    for tok in _PARENT_TOKENS:
        if tok in t:
            return tok.title() if tok != "parent" else "Parent"
    return None


def parse_email_instruction_fields(text: str) -> list[str]:
    """Return canonical field keys requested for email when user asks.

    Canonical keys: subjects, board, class, agreed_price, location, parent
    """
    t = (text or "").lower()
    if not ("email" in t or "mail" in t):
        return []
    if not any(k in t for k in ["include", "should have", "should include", "send", "details", "mention"]):
        return []
    keys: list[str] = []
    def add(k: str):
        if k not in keys:
            keys.append(k)
    # Look for explicit field words
    if re.search(r"subjects?", t):
        add("subjects")
    if re.search(r"\bboard\b", t):
        add("board")
    if re.search(r"\bclass|grade|standard|std\b", t):
        add("class")
    if re.search(r"agreed\s*price|final\s*price|price", t):
        add("agreed_price")
    if re.search(r"location|city|area", t):
        add("location")
    if re.search(r"parent|guardian|father|mother", t):
        add("parent")
    # Comma-separated after include/subject
    m = re.search(r"(?:include|details|subject)\s*[:\-]\s*([^\n]+)", t)
    if m:
        for part in re.split(r"[,/]| and ", m.group(1)):
            p = part.strip()
            if not p:
                continue
            if "subject" in p:
                add("subjects")
            elif "board" in p:
                add("board")
            elif "class" in p or "grade" in p or "standard" in p or "std" in p:
                add("class")
            elif "price" in p:
                add("agreed_price")
            elif "location" in p or "city" in p or "area" in p:
                add("location")
            elif any(tok in p for tok in _PARENT_TOKENS):
                add("parent")
    return keys


def _update_lead_structured_fields_from_text(lead: Lead, text: str) -> None:
    extra = {**(lead.extra_data or {})}
    # Subjects
    subjs = extract_subjects(text)
    if subjs:
        prev = list(extra.get("subjects", []))
        for s in subjs:
            if s not in prev:
                prev.append(s)
        extra["subjects"] = prev
    # Board
    brd = extract_board(text)
    if brd and not (extra.get("board")):
        extra["board"] = brd
    # Class
    cls = extract_student_class(text)
    if cls and not (extra.get("class")):
        extra["class"] = cls
    # Location
    loc = extract_location(text)
    if loc and not (extra.get("location")):
        extra["location"] = loc
    # Parent role
    ptype = _detect_parent_role(text)
    if ptype and not (extra.get("parent_type")):
        extra["parent_type"] = ptype
        if not (lead.role or "").strip():
            lead.role = "Parent"
    # Email instruction keys
    req = parse_email_instruction_fields(text)
    if req:
        prev_req = list(extra.get("email_instructions", []))
        for r in req:
            if r not in prev_req:
                prev_req.append(r)
        extra["email_instructions"] = prev_req
    lead.extra_data = extra

def extract_greet_message(bot: BotConfig) -> str:
    """Return a short, human first message.

    Priority order:
    1) bot.first_message (explicit field)
    2) bot.welcome_message (explicit field)
    3) first_message:/greet: markers inside training_prompt
    4) Smart fallback using brand/bot name (never echo meta instructions)
    """
    # Highest priority: explicit field on the model
    fm = (getattr(bot, "first_message", "") or "").strip()
    if fm:
        return fm
    wm = (getattr(bot, "welcome_message", "") or "").strip()
    if wm:
        return wm

    tp = (getattr(bot, "training_prompt", "") or "")
    # Look for explicit markers first
    m1 = re.search(r"first_message\s*:\s*(.+)", tp, re.I)
    if m1:
        return m1.group(1).strip()[:220]
    m2 = re.search(r"greet\s*:\s*(.+)", tp, re.I)
    if m2:
        return m2.group(1).strip()[:220]

    # Fallback: derive a concise welcome without echoing meta lines
    lines = [l.strip() for l in tp.splitlines() if l.strip()]
    for l in lines:
        # Skip meta/instructional or heading-like lines
        if re.match(r"(?i)^(you\s+are|you’re|internal|negotiation|sales|tone|policy|minimum|primary|rules|—|---|\*|#|\d+\.)", l):
            continue
        if len(l) > 100:
            l = l[:100].rstrip() + "…"
        return f"{l}"[:220]

    brand = (getattr(bot, "brand_name", "") or bot.name or "us").strip()
    return f"Hello! How can I help with {brand} today?"


def ensure_session_lead(bot: BotConfig, session: WidgetSession) -> Lead:
    lead = session.leads.order_by("-created_at").first()
    if lead:
        return lead
    lead = Lead.objects.create(bot_config=bot, session=session)
    try:
        _trigger_webhooks(bot, lead, WebhookIntegration.EventTypeChoices.LEAD_CAPTURED)
    except Exception:
        pass
    return lead


def append_status_history(lead: Lead, new_status: str):
    hist = list(lead.status_history or [])
    hist.append({"at": timezone.now().isoformat(), "from": lead.status, "to": new_status})
    lead.status_history = hist
    lead.status_updated_at = timezone.now()


def within_pricing_rules(bot: BotConfig, price: Decimal) -> bool:
    # If no pricing set, allow
    if bot.base_price is None and bot.min_price is None and bot.max_discount_percent is None:
        return True

    # Respect min price
    if bot.min_price is not None and price < bot.min_price:
        return False

    # Respect max discount relative to base
    if bot.base_price is not None and bot.max_discount_percent is not None:
        max_discount_price = bot.base_price * (Decimal(1) - Decimal(bot.max_discount_percent) / Decimal(100))
        if price < max_discount_price:
            return False

    return True


def extract_confirmation_rules(bot: BotConfig) -> dict:
    """Parse simple, admin-provided confirmation rules from training_prompt.

    Supported patterns inside training_prompt (case-insensitive):
    - "confirm_on_price_agreement: true|false"
    - "contact_share_confirms: true|false"  (controls auto-confirm when contact shared after intent)
    - "confirm keywords: word1, word2, phrase three"  (comma-separated list)
    Additionally, if the prompt contains phrases like "confirm when price is agreed",
    we auto-enable confirm_on_price_agreement.
    """
    rules = {
        "confirm_on_price_agreement": False,
        "contact_share_confirms": True,
        "confirm_keywords": [],
    }
    tp = (getattr(bot, "training_prompt", "") or "").lower()
    if not tp:
        return rules

    # Explicit boolean flags
    m_price = re.search(r"confirm_on_price_agreement\s*:\s*(true|false)", tp)
    if m_price:
        rules["confirm_on_price_agreement"] = (m_price.group(1) == "true")
    else:
        # Heuristic phrase
        if re.search(r"confirm\s+when\s+price\s+is\s+agreed|confirm\s+on\s+price\s+agreement", tp):
            rules["confirm_on_price_agreement"] = True

    m_contact = re.search(r"contact_share_confirms\s*:\s*(true|false)", tp)
    if m_contact:
        rules["contact_share_confirms"] = (m_contact.group(1) == "true")

    # Keywords list
    m_keywords = re.search(r"confirm(?:ation)?\s*keywords?\s*:\s*(.+)", tp)
    if m_keywords:
        raw = m_keywords.group(1)
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        rules["confirm_keywords"] = parts

    return rules


def maybe_update_lifecycle_from_message(bot: BotConfig, lead: Lead, text: str) -> tuple[Lead, bool, bool]:
    """Update lead fields/status based on a single incoming user message.
    Returns (lead, status_changed, confirmed_now).
    """
    status_changed = False
    confirmed_now = False
    tl = (text or "").strip()
    if not tl:
        return lead, status_changed, confirmed_now

    # Detect intent
    intent = bool(INTENT_PATTERNS.search(tl))
    if intent:
        lead.extra_data = {**(lead.extra_data or {}), "intent": True}
        if lead.status == Lead.StatusChoices.NEW:
            append_status_history(lead, Lead.StatusChoices.QUALIFIED)
            lead.status = Lead.StatusChoices.QUALIFIED
            status_changed = True

    # Detect and store contact info from free text
    email_m = EMAIL_PAT.search(tl)
    phone_m = PHONE_PAT.search(tl)
    contact_found = False
    if email_m and not (lead.email or "").strip():
        lead.email = email_m.group(0)
        contact_found = True
    if phone_m and not (lead.phone or "").strip():
        lead.phone = phone_m.group(0)
        contact_found = True
    # Detect name once
    if not (lead.name or "").strip():
        name_m = NAME_PAT.search(tl)
        if name_m:
            _cand = name_m.group(1).strip().title()
            if _plausible_name(_cand):
                lead.name = _cand

    # Capture structured details like subjects, board, class, location, and email instructions
    try:
        _update_lead_structured_fields_from_text(lead, tl)
    except Exception:
        pass

    # Track whether we already have all required contact details
    has_email = bool((lead.email or "").strip())
    has_name = bool((lead.name or "").strip())
    has_phone = bool((lead.phone or "").strip())
    has_required_contact = bool(has_name and has_email and has_phone)

    # Capture any prices mentioned
    nums = extract_prices(tl)
    if nums:
        if lead.initial_price is None:
            lead.initial_price = nums[0]
        # negotiation detection
        if NEGOTIATE_PATTERNS.search(tl):
            lead.negotiated = True
            if lead.status in {Lead.StatusChoices.NEW, Lead.StatusChoices.QUALIFIED}:
                append_status_history(lead, Lead.StatusChoices.NEGOTIATING)
                lead.status = Lead.StatusChoices.NEGOTIATING
                status_changed = True

    # Confirmation detection (admin-configurable)
    rules = extract_confirmation_rules(bot)
    lower_text = tl.lower()
    kw_list = rules.get("confirm_keywords", [])
    matched_kw = next((kw for kw in kw_list if kw and kw in lower_text), None)
    # Consider price-agreement triggers only if admin enabled
    price_agree_trigger = bool(rules.get("confirm_on_price_agreement")) and (
        bool(nums) and bool(PRICE_AGREE_HINTS.search(tl))
    )
    confirmed = bool(AGREE_PATTERNS.search(tl)) or bool(matched_kw) or price_agree_trigger
    disagreed = bool(DISAGREE_PATTERNS.search(tl))
    if confirmed:
        # Remember that the user agreed, and capture the last numeric as agreed price when compliant
        extra = {**(lead.extra_data or {})}
        extra["agreed"] = True
        agreed: Optional[Decimal] = nums[-1] if nums else None
        if agreed is None and lead.initial_price is not None and within_pricing_rules(bot, lead.initial_price):
            agreed = lead.initial_price
        if agreed is not None and within_pricing_rules(bot, agreed):
            lead.agreed_price = agreed
        # If price violates guardrails, escalate instead of confirm
        if agreed is not None and not within_pricing_rules(bot, agreed):
            append_status_history(lead, Lead.StatusChoices.ESCALATED)
            lead.status = Lead.StatusChoices.ESCALATED
            lead.confirmation_summary = "Escalated due to out-of-policy pricing agreement attempt."
            status_changed = True
        else:
            # Only mark as CONFIRMED once all required contact details are present
            if has_required_contact:
                append_status_history(lead, Lead.StatusChoices.CONFIRMED)
                lead.status = Lead.StatusChoices.CONFIRMED
                lead.confirmed_at = timezone.now()
                lead.confirmation_source = Lead.ConfirmationSourceChoices.BOT
                # Build detailed confirmation summary with negotiation/discount
                if not lead.confirmation_summary:
                    summary_parts: list[str] = []
                    if matched_kw:
                        summary_parts.append(f"Confirmed via keyword: {matched_kw}.")
                    else:
                        summary_parts.append("User agreed in chat.")
                    if lead.agreed_price is not None:
                        summary_parts.append(f"Agreed at {lead.agreed_price}.")
                        if lead.initial_price is not None and lead.initial_price != lead.agreed_price:
                            try:
                                diff = (lead.initial_price - lead.agreed_price)
                                pct = (diff / lead.initial_price * Decimal("100")).quantize(Decimal("0.01"))
                                lead.negotiated = True or lead.negotiated
                                summary_parts.append(f"Discount vs initial: {diff} ({pct}%).")
                            except Exception:
                                pass
                        if bot.base_price is not None:
                            try:
                                base_diff = (bot.base_price - lead.agreed_price)
                                base_pct = (base_diff / bot.base_price * Decimal("100")).quantize(Decimal("0.01"))
                                summary_parts.append(f"Discount vs base: {base_diff} ({base_pct}%).")
                            except Exception:
                                pass
                    lead.confirmation_summary = " ".join(summary_parts)
                status_changed = True
                confirmed_now = True
            else:
                # Wait for mandatory details before confirming
                extra["needs_contact"] = True
        lead.extra_data = extra
    elif disagreed:
        # Mark as Closed – Lost; try to capture a reason and ask for contact if missing
        reason = None
        for pat in [r"too expensive", r"not interested", r"can't", r"cannot", r"later", r"not now", r"don't want", r"do not want"]:
            if re.search(pat, lower_text):
                reason = pat
                break
        extra = {**(lead.extra_data or {})}
        extra["lost"] = True
        if reason:
            extra["lost_reason"] = reason
        if not (lead.name or "").strip() or not (lead.email or "").strip() or not (lead.phone or "").strip():
            extra["needs_contact"] = True
        append_status_history(lead, Lead.StatusChoices.CLOSED_LOST)
        lead.status = Lead.StatusChoices.CLOSED_LOST
        lead.confirmation_summary = lead.confirmation_summary or "User declined to proceed."
        status_changed = True
        lead.extra_data = extra

    # If visitor shared contact details later, confirm only if they had agreed and mandatory details are present
    if (
        not confirmed
        and rules.get("contact_share_confirms", True)
        and contact_found
        and (lead.extra_data or {}).get("agreed") is True
        and has_required_contact
        and lead.status not in {Lead.StatusChoices.CONFIRMED, Lead.StatusChoices.CLOSED_WON, Lead.StatusChoices.CLOSED_LOST, Lead.StatusChoices.ESCALATED}
    ):
        append_status_history(lead, Lead.StatusChoices.CONFIRMED)
        lead.status = Lead.StatusChoices.CONFIRMED
        lead.confirmed_at = timezone.now()
        lead.confirmation_source = Lead.ConfirmationSourceChoices.BOT
        lead.confirmation_summary = lead.confirmation_summary or "Contact shared after expressed intent."
        status_changed = True
        confirmed_now = True

    lead.save()
    # Trigger webhooks best-effort; never break widget flow on webhook errors
    try:
        _trigger_webhooks(bot, lead, WebhookIntegration.EventTypeChoices.LEAD_CAPTURED)
        if confirmed_now and lead.status == Lead.StatusChoices.CONFIRMED:
            _trigger_webhooks(bot, lead, WebhookIntegration.EventTypeChoices.LEAD_CONFIRMED)
    except Exception:
        pass
    return lead, status_changed, confirmed_now


def maybe_confirm_on_contact_submission(bot: BotConfig, lead: Lead) -> tuple[Lead, bool]:
    status_changed = False
    has_name = bool((lead.name or "").strip())
    has_email = bool((lead.email or "").strip())
    has_phone = bool((lead.phone or "").strip())
    has_required_contact = bool(has_name and has_email and has_phone)
    agreed = (lead.extra_data or {}).get("agreed") is True
    rules = extract_confirmation_rules(bot)
    contact_share_confirms = rules.get("contact_share_confirms", True)
    if contact_share_confirms and has_required_contact and agreed and lead.status not in {Lead.StatusChoices.CONFIRMED, Lead.StatusChoices.CLOSED_WON, Lead.StatusChoices.CLOSED_LOST}:
        append_status_history(lead, Lead.StatusChoices.CONFIRMED)
        lead.status = Lead.StatusChoices.CONFIRMED
        lead.confirmed_at = timezone.now()
        lead.confirmation_source = Lead.ConfirmationSourceChoices.BOT
        lead.confirmation_summary = lead.confirmation_summary or "Contact details submitted after agreement."
        status_changed = True
        lead.save()
        try:
            _trigger_webhooks(bot, lead, WebhookIntegration.EventTypeChoices.LEAD_CONFIRMED)
        except Exception:
            pass
    return lead, status_changed


def _trigger_webhooks(bot: BotConfig, lead: Lead, event_type: str) -> None:
    """Send lead data to any active webhooks for this bot and event.

    This is synchronous but guarded with short timeouts and broad exception
    handling so that widget performance is not blocked by external issues.
    """

    try:
        integrations = WebhookIntegration.objects.filter(
            bot=bot, event_type=event_type, is_active=True
        )
        if not integrations.exists():
            return
        payload = {
            "event_type": event_type,
            "bot": {
                "id": bot.id,
                "name": bot.name,
                "public_id": bot.public_id,
                "business": bot.business.name if bot.business else None,
            },
            "lead": {
                "id": lead.id,
                "status": lead.status,
                "name": lead.name,
                "email": lead.email,
                "phone": lead.phone,
                "role": lead.role,
                "extra_data": lead.extra_data,
                "initial_price": str(lead.initial_price) if lead.initial_price is not None else None,
                "agreed_price": str(lead.agreed_price) if lead.agreed_price is not None else None,
                "negotiated": lead.negotiated,
                "created_at": lead.created_at.isoformat() if lead.created_at else None,
                "confirmed_at": lead.confirmed_at.isoformat() if lead.confirmed_at else None,
            },
        }
        for wh in integrations:
            try:
                requests.post(wh.url, json=payload, timeout=3)
            except Exception:
                continue
    except Exception:
        return


def send_business_notification_if_needed(lead: Lead):
    # Only notify once the lead is confirmed AND we have at least one contact detail
    if lead.status != Lead.StatusChoices.CONFIRMED:
        return
    if lead.notification_sent_at:
        return
    # Require all mandatory details: Name, Email, and Phone must be present before notifying
    if not ((lead.name or "").strip() and (lead.email or "").strip() and (lead.phone or "").strip()):
        return
    # Also require that the agreed price is decided
    if lead.agreed_price is None:
        return
    business_email = lead.bot_config.business.contact_email if lead.bot_config and lead.bot_config.business else None
    if not business_email:
        return
    # Prepare dynamic fields
    bot = lead.bot_config
    summary_text = ""
    try:
        if lead.session_id:
            last_msgs = list(WidgetMessage.objects.filter(session=lead.session).order_by("created_at"))
            # Combine admin-provided preferences with dynamic user-requested fields for email
            dyn_prefs = []
            req_fields = (lead.extra_data or {}).get("email_instructions") or []
            if req_fields:
                dyn_prefs.append(
                    "Include clear bullets for the following fields if present: "
                    + ", ".join(req_fields)
                    + "."
                )
            extra_instr = getattr(bot, "email_summary_instructions", "")
            if dyn_prefs:
                extra_instr = (extra_instr + "\n" + "\n".join(dyn_prefs)).strip()
            summary_text = summarize_for_email(bot, last_msgs, extra_instr)
    except Exception:
        summary_text = ""

    discount_vs_initial = ""
    discount_vs_base = ""
    try:
        if lead.initial_price is not None and lead.agreed_price is not None and lead.initial_price != lead.agreed_price:
            diff = (lead.initial_price - lead.agreed_price)
            pct = (diff / lead.initial_price * Decimal("100")).quantize(Decimal("0.01"))
            discount_vs_initial = f"Discount vs initial: {diff} ({pct}%)."
        if bot and bot.base_price is not None and lead.agreed_price is not None:
            base_diff = (bot.base_price - lead.agreed_price)
            base_pct = (base_diff / bot.base_price * Decimal("100")).quantize(Decimal("0.01"))
            discount_vs_base = f"Discount vs base: {base_diff} ({base_pct}%)."
    except Exception:
        pass

    # Template-aware subject/body
    subject_tmpl = (getattr(bot, "confirmed_email_subject_template", "") or "").strip()
    body_tmpl = (getattr(bot, "confirmed_email_body_template", "") or "").strip()
    fields = {
        "bot_name": bot.name,
        "business_name": bot.business.name if bot.business else "",
        "status": lead.get_status_display(),
        "confirmed_at": str(lead.confirmed_at),
        "lead_name": lead.name or "-",
        "lead_email": lead.email or "-",
        "lead_phone": lead.phone or "-",
        "lead_role": lead.role or "-",
        "lead_budget": (lead.extra_data or {}).get("budget") or "-",
        "lead_location": (lead.extra_data or {}).get("location") or "-",
        # Newly exposed structured fields for templates
        "subjects": ", ".join((lead.extra_data or {}).get("subjects", [])) or "-",
        "board": (lead.extra_data or {}).get("board") or "-",
        "student_class": (lead.extra_data or {}).get("class") or "-",
        "parent_type": (lead.extra_data or {}).get("parent_type") or "-",
        "initial_price": lead.initial_price or "-",
        "agreed_price": lead.agreed_price or "-",
        "negotiated": "Yes" if lead.negotiated else "No",
        "confirmation_summary": lead.confirmation_summary or "-",
        "discount_vs_initial": discount_vs_initial,
        "discount_vs_base": discount_vs_base,
        "summary": summary_text,
    }

    if subject_tmpl:
        subject = subject_tmpl.format(**fields)
    else:
        if (lead.name or "").strip() and lead.agreed_price is not None:
            subject = f"✅ Lead confirmed – {lead.name} agreed for {bot.name} at {lead.agreed_price}"
        else:
            subject = f"✅ Lead confirmed – {bot.name}"

    if body_tmpl:
        body = body_tmpl.format(**fields)
    else:
        opener = (
            f"{lead.name} agreed to purchase {bot.name} at {lead.agreed_price}."
            if (lead.name or "").strip() and lead.agreed_price is not None
            else "Lead confirmed by chatbot."
        )
        body_lines = [
            opener,
            "",
            f"Bot: {bot.name}",
            f"Business: {bot.business.name}",
            f"Status: {lead.get_status_display()}",
            f"Confirmed at: {lead.confirmed_at}",
            f"Name: {lead.name or '-'}",
            f"Email: {lead.email or '-'}",
            f"Phone: {lead.phone or '-'}",
            f"Role/type: {lead.role or '-'}",
            f"Budget: {(lead.extra_data or {}).get('budget') or '-'}",
            # Structured details (if present)
            *( [f"Parent type: {(lead.extra_data or {}).get('parent_type')}"] if (lead.extra_data or {}).get("parent_type") else [] ),
            *( [f"Board: {(lead.extra_data or {}).get('board')}"] if (lead.extra_data or {}).get("board") else [] ),
            *( [f"Class: {(lead.extra_data or {}).get('class')}"] if (lead.extra_data or {}).get("class") else [] ),
            *( [f"Subjects: {', '.join((lead.extra_data or {}).get('subjects', []))}"] if (lead.extra_data or {}).get("subjects") else [] ),
            f"Location: {(lead.extra_data or {}).get('location') or '-'}",
            f"Initial price: {lead.initial_price or '-'}",
            f"Agreed price: {lead.agreed_price or '-'}",
            f"Negotiated: {'Yes' if lead.negotiated else 'No'}",
            f"Confirmation summary: {lead.confirmation_summary or '-'}",
        ]
        if discount_vs_initial:
            body_lines.append(discount_vs_initial)
        if discount_vs_base:
            body_lines.append(discount_vs_base)
        # Requested email details section (based on chat instructions)
        req_fields = (lead.extra_data or {}).get("email_instructions") or []
        if req_fields:
            body_lines.append("")
            body_lines.append("Requested details (from chat instruction):")
            def _val_for(key: str) -> str:
                ed = (lead.extra_data or {})
                if key == "subjects":
                    vals = ed.get("subjects", [])
                    return ", ".join(vals) if vals else "-"
                if key == "board":
                    return ed.get("board") or "-"
                if key == "class":
                    return ed.get("class") or "-"
                if key == "agreed_price":
                    return str(lead.agreed_price or "-")
                if key == "location":
                    return ed.get("location") or "-"
                if key == "parent":
                    return (lead.role or ed.get("parent_type") or "-")
                return "-"
            for key in req_fields:
                label = {
                    "subjects": "Subjects",
                    "board": "Board",
                    "class": "Class",
                    "agreed_price": "Agreed price",
                    "location": "Location",
                    "parent": "Parent/Guardian",
                }.get(key, key.title())
                body_lines.append(f"- {label}: {_val_for(key)}")
        if summary_text:
            body_lines.append("")
            body_lines.append("Conversation Summary:")
            body_lines.append(summary_text)
        body = "\n".join(body_lines)

    try:
        print(f"[Lead notification] Sending to {business_email} for lead {lead.id} (status={lead.status})")
        send_mail(subject, body, None, [business_email], fail_silently=False)
        lead.notification_sent_at = timezone.now()
        lead.save(update_fields=["notification_sent_at"])
        print("[Lead notification] Sent successfully.")
    except Exception as e:
        print(f"[Lead notification] Failed to send: {e}")
        pass


def send_lost_lead_notification_if_needed(lead: Lead):
    """Notify business when a user declines to purchase but contact is available.

    Uses lead.extra_data['lost_emailed'] to de-duplicate without affecting confirmed notifications.
    """
    try:
        extra = lead.extra_data or {}
        if lead.status != Lead.StatusChoices.CLOSED_LOST:
            return
        if extra.get("lost_emailed") is True:
            return
        business_email = lead.bot_config.business.contact_email if lead.bot_config and lead.bot_config.business else None
        if not business_email:
            return
        if not ((lead.name or "").strip() and (lead.email or "").strip() and (lead.phone or "").strip()):
            # Only send once we have contact to hand over
            return
        reason = (extra.get("lost_reason") or "User declined").capitalize()
        bot = lead.bot_config
        # Optional summary for lost context
        summary_text = ""
        try:
            if lead.session_id:
                last_msgs = list(WidgetMessage.objects.filter(session=lead.session).order_by("created_at"))
                summary_text = summarize_for_email(bot, last_msgs, getattr(bot, "email_summary_instructions", ""))
        except Exception:
            pass

        subject_tmpl = (getattr(bot, "lost_email_subject_template", "") or "").strip()
        body_tmpl = (getattr(bot, "lost_email_body_template", "") or "").strip()
        fields = {
            "bot_name": bot.name,
            "business_name": bot.business.name if bot.business else "",
            "status": lead.get_status_display(),
            "lead_name": lead.name or "-",
            "lead_email": lead.email or "-",
            "lead_phone": lead.phone or "-",
            "initial_price": lead.initial_price or "-",
            "agreed_price": lead.agreed_price or "-",
            "negotiated": "Yes" if lead.negotiated else "No",
            "lost_reason": reason,
            "summary": summary_text or (lead.confirmation_summary or "-"),
        }

        if subject_tmpl:
            subject = subject_tmpl.format(**fields)
        else:
            subject = f"⚠️ Lead not converted – {bot.name}: {reason}"

        if body_tmpl:
            body = body_tmpl.format(**fields)
        else:
            body_lines = [
                f"The user declined to proceed ({reason}). Please follow up.",
                "",
                f"Bot: {bot.name}",
                f"Business: {bot.business.name}",
                f"Status: {lead.get_status_display()}",
                f"Name: {lead.name or '-'}",
                f"Email: {lead.email or '-'}",
                f"Phone: {lead.phone or '-'}",
                f"Initial price: {lead.initial_price or '-'}",
                f"Agreed price: {lead.agreed_price or '-'}",
                f"Negotiated: {'Yes' if lead.negotiated else 'No'}",
                f"Notes: {lead.confirmation_summary or '-'}",
            ]
            if summary_text:
                body_lines.append("")
                body_lines.append("Conversation Summary:")
                body_lines.append(summary_text)
            body = "\n".join(body_lines)
        try:
            print(f"[Lost lead notification] Sending to {business_email} for lead {lead.id} (status={lead.status})")
            send_mail(subject, body, None, [business_email], fail_silently=False)
            extra["lost_emailed"] = True
            lead.extra_data = extra
            lead.save(update_fields=["extra_data"])
            print("[Lost lead notification] Sent successfully.")
        except Exception as e:  # pragma: no cover - defensive
            print(f"[Lost lead notification] Failed to send: {e}")
    except Exception:
        pass


def get_session_message_stats(session: WidgetSession) -> tuple[int, Optional[datetime]]:
    msgs = list(session.messages.order_by("created_at").values_list("created_at", flat=True))
    first = msgs[0] if msgs else None
    return len(msgs), first


def sanitize_reply(bot: BotConfig, text: str) -> str:
    """Ensure the bot never quotes a price outside configured policy.

    If any numeric amount in the reply violates guardrails, replace the pricing
    part with a compliant message. Keep the reply concise.
    """
    prices = extract_prices(text)
    for p in prices:
        if not within_pricing_rules(bot, p):
            return (
                "I can’t quote that exact price, but I can share options within our policy. "
                "What’s your budget?"
            )
    return text
