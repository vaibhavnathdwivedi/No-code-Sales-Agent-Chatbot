from __future__ import annotations

import json
import logging
from typing import Any

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.db.models import Count, Avg
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .forms import BusinessForm, BotConfigForm, LeadNotesForm
from .models import (
    Business,
    BotConfig,
    ChatTestSession,
    ChatTestMessage,
    MessageSenderChoices,
    WidgetSession,
    WidgetMessage,
    Lead,
    AiErrorEvent,
    AiErrorSource,
)
from .services.ai_service import generate_bot_reply
from .services.lead_service import (
    ensure_session_lead,
    maybe_update_lifecycle_from_message,
    maybe_confirm_on_contact_submission,
    send_business_notification_if_needed,
    get_session_message_stats,
    sanitize_reply,
    extract_greet_message,
    extract_prices,
    send_lost_lead_notification_if_needed,
)
from .services.widget_service import generate_session_key


logger = logging.getLogger(__name__)


def login_view(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("dashboard")
    if request.method == "POST":
        form = AuthenticationForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            return redirect("dashboard")
    else:
        form = AuthenticationForm(request)
    return render(request, "auth/login.html", {"form": form})


def signup_view(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("dashboard")
    if request.method == "POST":
        form = UserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            return redirect("dashboard")
    else:
        form = UserCreationForm()
    return render(request, "auth/signup.html", {"form": form})


@login_required(login_url="login")
def logout_view(request: HttpRequest) -> HttpResponse:
    logout(request)
    return redirect("login")


def _staff_check(user) -> bool:
    return bool(user and user.is_authenticated and user.is_staff)


def staff_required(view_func):
    """Decorator to require an authenticated staff user for a view."""

    @login_required(login_url="login")
    @user_passes_test(_staff_check, login_url="login")
    def _wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        return view_func(request, *args, **kwargs)

    return _wrapped


@login_required(login_url="login")
def dashboard(request: HttpRequest) -> HttpResponse:
    businesses = Business.objects.filter(owner=request.user)
    bots = BotConfig.objects.filter(business__owner=request.user)
    business_count = businesses.count()
    bot_count = bots.count()

    bot_ids = list(bots.values_list("id", flat=True))
    leads_qs = Lead.objects.filter(bot_config__in=bot_ids)
    now = timezone.now()
    start_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    leads_this_month = leads_qs.filter(created_at__gte=start_of_month).count()
    messages_today = WidgetMessage.objects.filter(
        session__bot_config__in=bot_ids,
        created_at__date=now.date(),
    ).count()

    # KPI cards
    total_leads = leads_qs.count()
    active_bots = bots.filter(status=BotConfig.StatusChoices.APPROVED).count()
    confirmed_leads = leads_qs.filter(status=Lead.StatusChoices.CONFIRMED).count()
    conversion_rate = (confirmed_leads / total_leads * 100.0) if total_leads else 0.0

    # Lead analytics series (last 7 days)
    categories: list[str] = []
    leads_series: list[int] = []
    conversions_series: list[int] = []
    for i in range(6, -1, -1):
        day = now - timezone.timedelta(days=i)
        start = day.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timezone.timedelta(days=1)
        leads_series.append(
            leads_qs.filter(created_at__gte=start, created_at__lt=end).count()
        )
        conversions_series.append(
            leads_qs.filter(
                status=Lead.StatusChoices.CONFIRMED,
                confirmed_at__gte=start,
                confirmed_at__lt=end,
            ).count()
        )
        categories.append(start.isoformat())

    chart_data = {
        "categories": categories,
        "leads": leads_series,
        "conversions": conversions_series,
    }

    # Recent activity feed from latest leads
    recent = list(leads_qs.order_by("-created_at")[:5])
    def _rel_time(dt):
        try:
            delta = now - dt
            s = int(delta.total_seconds())
            if s < 60:
                return "just now"
            m = s // 60
            if m < 60:
                return f"{m} min ago"
            h = m // 60
            if h < 24:
                return f"{h} hour{'s' if h != 1 else ''} ago"
            d = h // 24
            return f"{d} day{'s' if d != 1 else ''} ago"
        except Exception:
            return "recently"

    activities = []
    for lead in recent:
        if lead.status == Lead.StatusChoices.CONFIRMED:
            title = "Sale Confirmed"
            icon = "fa-check"
        else:
            title = "New Lead Captured"
            icon = "fa-user-plus"
        activities.append({
            "icon": icon,
            "title": title,
            "time": _rel_time(lead.created_at),
        })

    context = {
        "business_count": business_count,
        "bot_count": bot_count,
        "bot_list": bots,
        "recent_activity": activities,
        "recent_leads": recent,
        "leads_this_month": leads_this_month,
        "messages_today": messages_today,
        "total_leads": total_leads,
        "active_bots": active_bots,
        "conversion_rate": conversion_rate,
        "chart_data_json": json.dumps(chart_data),
        "activity_feed_json": json.dumps(activities),
    }
    return render(request, "dashboard/index.html", context)


@login_required(login_url="login")
def analytics_overview(request: HttpRequest) -> HttpResponse:
    """Global analytics page with per-bot business metrics and AI error overview."""

    now = timezone.now()
    last_7_days = now - timezone.timedelta(days=7)
    last_30_days = now - timezone.timedelta(days=30)

    bots = BotConfig.objects.select_related("business").filter(business__owner=request.user).order_by("business__name", "name")
    bot_ids = list(bots.values_list("id", flat=True))

    total_sessions_all = WidgetSession.objects.filter(bot_config__in=bot_ids).count()
    total_leads_all = Lead.objects.filter(bot_config__in=bot_ids).count()
    total_sessions_7 = WidgetSession.objects.filter(bot_config__in=bot_ids, created_at__gte=last_7_days).count()
    total_sessions_30 = WidgetSession.objects.filter(bot_config__in=bot_ids, created_at__gte=last_30_days).count()
    total_leads_7 = Lead.objects.filter(bot_config__in=bot_ids, created_at__gte=last_7_days).count()
    total_leads_30 = Lead.objects.filter(bot_config__in=bot_ids, created_at__gte=last_30_days).count()
    bot_rows: list[dict[str, Any]] = []
    for bot in bots:
        sessions_qs = bot.widget_sessions.all()
        leads_qs = bot.leads.all()
        session_count = sessions_qs.count()
        lead_count = leads_qs.count()
        message_count = WidgetMessage.objects.filter(session__bot_config=bot).count()
        avg_messages_session = message_count / session_count if session_count else 0
        error_count = bot.ai_error_events.count()

        # Lead stages
        stage_counts = {k: 0 for k, _ in Lead.StatusChoices.choices}
        for row in leads_qs.values("status").annotate(c=Count("id")):
            stage_counts[row["status"]] = row["c"]

        # Conversion metrics
        conversion_rate = (stage_counts.get(Lead.StatusChoices.CONFIRMED, 0) / session_count * 100.0) if session_count else 0.0

        # Negotiation stats
        asked_prices = list(leads_qs.exclude(initial_price__isnull=True).values_list("initial_price", flat=True))
        agreed_prices = list(leads_qs.exclude(agreed_price__isnull=True).values_list("agreed_price", flat=True))
        avg_asked = float(sum(asked_prices) / len(asked_prices)) if asked_prices else 0.0
        avg_agreed = float(sum(agreed_prices) / len(agreed_prices)) if agreed_prices else 0.0
        avg_discount = 0.0
        if bot.base_price and agreed_prices:
            try:
                avg_discount = max(0.0, (float(bot.base_price) - avg_agreed) / float(bot.base_price) * 100.0)
            except Exception:
                avg_discount = 0.0

        # Efficiency: avg messages per lead, time to confirmation
        leads_with_sessions = leads_qs.exclude(session__isnull=True)
        msg_counts_for_leads: list[int] = []
        time_to_confirm_minutes: list[float] = []
        for lead in leads_with_sessions.select_related("session"):
            count_msgs = WidgetMessage.objects.filter(session=lead.session).count()
            msg_counts_for_leads.append(count_msgs)
            if lead.confirmed_at:
                first_ts = WidgetMessage.objects.filter(session=lead.session).order_by("created_at").values_list("created_at", flat=True).first()
                if first_ts:
                    delta = (lead.confirmed_at - first_ts).total_seconds() / 60.0
                    time_to_confirm_minutes.append(delta)

        avg_messages_per_lead = (sum(msg_counts_for_leads) / len(msg_counts_for_leads)) if msg_counts_for_leads else 0.0
        avg_time_to_confirm = (sum(time_to_confirm_minutes) / len(time_to_confirm_minutes)) if time_to_confirm_minutes else 0.0

        # Bot vs escalated
        bot_confirmed = leads_qs.filter(status=Lead.StatusChoices.CONFIRMED, confirmation_source=Lead.ConfirmationSourceChoices.BOT).count()
        escalated = stage_counts.get(Lead.StatusChoices.ESCALATED, 0)
        pct_bot_confirmed = (bot_confirmed / lead_count * 100.0) if lead_count else 0.0
        pct_escalated = (escalated / lead_count * 100.0) if lead_count else 0.0

        bot_rows.append(
            {
                "bot": bot,
                "session_count": session_count,
                "lead_count": lead_count,
                "avg_messages_session": avg_messages_session,
                "stage_counts": stage_counts,
                "sc_new": stage_counts.get(Lead.StatusChoices.NEW, 0),
                "sc_qualified": stage_counts.get(Lead.StatusChoices.QUALIFIED, 0),
                "sc_negotiating": stage_counts.get(Lead.StatusChoices.NEGOTIATING, 0),
                "sc_confirmed": stage_counts.get(Lead.StatusChoices.CONFIRMED, 0),
                "sc_escalated": stage_counts.get(Lead.StatusChoices.ESCALATED, 0),
                "sc_closed_won": stage_counts.get(Lead.StatusChoices.CLOSED_WON, 0),
                "sc_closed_lost": stage_counts.get(Lead.StatusChoices.CLOSED_LOST, 0),
                "conversion_rate": conversion_rate,
                "avg_asked": avg_asked,
                "avg_agreed": avg_agreed,
                "avg_discount": avg_discount,
                "avg_messages_per_lead": avg_messages_per_lead,
                "avg_time_to_confirm": avg_time_to_confirm,
                "pct_bot_confirmed": pct_bot_confirmed,
                "pct_escalated": pct_escalated,
                "error_count": error_count,
            }
        )

    ai_errors_last_7 = AiErrorEvent.objects.filter(bot_config__in=bot_ids, created_at__gte=last_7_days).count()

    top_error_bots = sorted(
        [row for row in bot_rows if row["error_count"] > 0],
        key=lambda r: r["error_count"],
        reverse=True,
    )[:5]

    context = {
        "bot_rows": bot_rows,
        "total_sessions_all": total_sessions_all,
        "total_leads_all": total_leads_all,
        "total_sessions_7": total_sessions_7,
        "total_sessions_30": total_sessions_30,
        "total_leads_7": total_leads_7,
        "total_leads_30": total_leads_30,
        "ai_errors_last_7": ai_errors_last_7,
        "top_error_bots": top_error_bots,
    }

    return render(request, "analytics/index.html", context)


@login_required(login_url="login")
def business_list(request: HttpRequest) -> HttpResponse:
    businesses = Business.objects.filter(owner=request.user).order_by("-created_at")
    return render(request, "businesses/list.html", {"businesses": businesses})


@login_required(login_url="login")
def business_detail(request: HttpRequest, pk: int) -> HttpResponse:
    business = get_object_or_404(Business, pk=pk, owner=request.user)
    bots = business.bot_configs.all().order_by("name")
    context = {
        "business": business,
        "bots": bots,
    }
    return render(request, "businesses/detail.html", context)


@login_required(login_url="login")
def business_create(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = BusinessForm(request.POST)
        if form.is_valid():
            business = form.save(commit=False)
            business.owner = request.user
            business.save()
            messages.success(request, "Business created successfully.")
            return redirect("business_detail", pk=business.pk)
    else:
        form = BusinessForm()

    return render(
        request,
        "businesses/form.html",
        {"form": form, "is_create": True},
    )


@login_required(login_url="login")
def business_edit(request: HttpRequest, pk: int) -> HttpResponse:
    business = get_object_or_404(Business, pk=pk, owner=request.user)

    if request.method == "POST":
        form = BusinessForm(request.POST, instance=business)
        if form.is_valid():
            form.save()
            messages.success(request, "Business updated successfully.")
            return redirect("business_detail", pk=business.pk)
    else:
        form = BusinessForm(instance=business)

    return render(
        request,
        "businesses/form.html",
        {"form": form, "business": business, "is_create": False},
    )


@login_required(login_url="login")
def bot_list(request: HttpRequest) -> HttpResponse:
    bots = BotConfig.objects.select_related("business").filter(business__owner=request.user).order_by("name")
    return render(request, "bots/list.html", {"bots": bots})


@login_required(login_url="login")
def bot_detail(request: HttpRequest, pk: int) -> HttpResponse:
    bot = get_object_or_404(
        BotConfig.objects.select_related("business").filter(business__owner=request.user),
        pk=pk,
    )

    widget_session_count = bot.widget_sessions.count()
    lead_count = bot.leads.count()

    widget_script_src: str | None = None
    if bot.status == BotConfig.StatusChoices.APPROVED:
        script_path = static("js/widget.js")
        widget_script_src = request.build_absolute_uri(script_path)

    context = {
        "bot": bot,
        "widget_session_count": widget_session_count,
        "lead_count": lead_count,
        "widget_script_src": widget_script_src,
    }
    return render(request, "bots/detail.html", context)


@staff_required
def bot_create(request: HttpRequest) -> HttpResponse:
    initial: dict[str, Any] = {}
    business_id = request.GET.get("business")
    if business_id:
        try:
            initial["business"] = Business.objects.get(pk=business_id, owner=request.user)
        except Business.DoesNotExist:
            pass

    if request.method == "POST":
        form = BotConfigForm(request.POST, request.FILES, user=request.user)
        if form.is_valid():
            bot = form.save()
            messages.success(request, "Bot configuration created successfully.")
            return redirect("bot_detail", pk=bot.pk)
    else:
        form = BotConfigForm(initial=initial, user=request.user)

    return render(
        request,
        "bots/form.html",
        {"form": form, "is_create": True},
    )


@staff_required
def bot_edit(request: HttpRequest, pk: int) -> HttpResponse:
    bot = get_object_or_404(BotConfig, pk=pk, business__owner=request.user)

    if request.method == "POST":
        form = BotConfigForm(request.POST, request.FILES, instance=bot, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Bot configuration updated successfully.")
            return redirect("bot_detail", pk=bot.pk)
    else:
        form = BotConfigForm(instance=bot, user=request.user)

    return render(
        request,
        "bots/form.html",
        {"form": form, "bot": bot, "is_create": False},
    )


@login_required(login_url="login")
def bot_leads(request: HttpRequest, pk: int) -> HttpResponse:
    """List leads captured for a specific bot."""

    bot = get_object_or_404(BotConfig, pk=pk, business__owner=request.user)
    leads = bot.leads.order_by("-created_at")
    context = {
        "bot": bot,
        "leads": leads,
    }
    return render(request, "bots/leads.html", context)


@login_required(login_url="login")
def bot_test_console(request: HttpRequest, pk: int) -> HttpResponse:
    bot = get_object_or_404(
        BotConfig.objects.select_related("business").filter(business__owner=request.user),
        pk=pk,
    )
    session = ChatTestSession.objects.create(bot_config=bot)
    context = {
        "bot": bot,
        "session": session,
    }
    return render(request, "bots/test_console.html", context)


@require_POST
@staff_required
def bot_set_status(request: HttpRequest, pk: int, status: str) -> HttpResponse:
    """Update a bot's status as part of the internal workflow.

    Allowed statuses are the values from BotConfig.StatusChoices. On success the
    user is redirected back to the bot detail page.
    """
    bot = get_object_or_404(BotConfig, pk=pk, business__owner=request.user)
    valid_statuses = {choice.value for choice in BotConfig.StatusChoices}
    if status not in valid_statuses:
        messages.error(request, "Invalid status change requested.")
        return redirect("bot_detail", pk=bot.pk)

    bot.status = status
    bot.save(update_fields=["status"])
    messages.success(request, f"Bot status updated to {bot.get_status_display()}.")
    return redirect("bot_detail", pk=bot.pk)


@require_POST
@login_required(login_url="login")
def bot_test_message_api(request: HttpRequest, pk: int) -> JsonResponse:
    bot = get_object_or_404(BotConfig, pk=pk, business__owner=request.user)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    message = (payload.get("message") or "").strip()
    if not message:
        return JsonResponse({"error": "Message is required."}, status=400)

    session_id = payload.get("session_id")
    if session_id:
        session = get_object_or_404(ChatTestSession, pk=session_id, bot_config=bot)
    else:
        session = ChatTestSession.objects.create(bot_config=bot)

    ChatTestMessage.objects.create(
        session=session,
        sender=MessageSenderChoices.USER,
        content=message,
    )

    conversation_messages = session.messages.order_by("created_at")

    try:
        bot_reply = generate_bot_reply(bot, conversation_messages, message)
        bot_reply = sanitize_reply(bot, bot_reply)
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception("Error generating reply for test console bot %s", bot.pk)
        AiErrorEvent.objects.create(
            bot_config=bot,
            source=AiErrorSource.TEST_CONSOLE,
            message=str(exc)[:1000],
        )
        bot_reply = (
            "Sorry, I'm having trouble responding right now. Please try again "
            "in a moment or contact the team directly."
        )

    ChatTestMessage.objects.create(
        session=session,
        sender=MessageSenderChoices.BOT,
        content=bot_reply,
    )

    messages_payload = [
        {
            "sender": m.sender,
            "content": m.content,
            "created_at": m.created_at.isoformat(),
        }
        for m in session.messages.order_by("created_at")
    ]

    return JsonResponse(
        {
            "session_id": session.pk,
            "messages": messages_payload,
        }
    )


@csrf_exempt
@require_POST
def widget_chat_api(request: HttpRequest) -> JsonResponse:
    """Public chat endpoint used by the embedded website widget.

    Expects JSON with bot_public_id, optional session_key, and message. Returns
    the session key and the full message history for that session.
    """

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    bot_public_id = (payload.get("bot_public_id") or "").strip()
    user_message = (payload.get("message") or "").strip()
    session_key = (payload.get("session_key") or "").strip() or None

    if not bot_public_id or not user_message:
        return JsonResponse({"error": "bot_public_id and message are required."}, status=400)

    try:
        bot = BotConfig.objects.get(public_id=bot_public_id)
    except BotConfig.DoesNotExist:
        return JsonResponse({"error": "Bot not found."}, status=404)

    if bot.status != BotConfig.StatusChoices.APPROVED or bot.status == BotConfig.StatusChoices.DISABLED:
        return JsonResponse({"error": "Chat is currently unavailable for this bot."}, status=403)

    if session_key:
        try:
            session = WidgetSession.objects.get(session_key=session_key, bot_config=bot)
        except WidgetSession.DoesNotExist:
            session_key = None
            session = None
    else:
        session = None

    if session is None:
        # Create new session
        session_key = generate_session_key()
        session = WidgetSession.objects.create(bot_config=bot, session_key=session_key)

    # Special init path: client asks for first message only
    if user_message == "__hello__":
        try:
            greet_text = extract_greet_message(bot)
        except Exception:
            greet_text = "Hi! I'm here to help — what are you looking for?"

        WidgetMessage.objects.create(
            session=session,
            sender=MessageSenderChoices.BOT,
            content=greet_text,
        )

        messages_payload = [
            {
                "sender": m.sender,
                "content": m.content,
                "created_at": m.created_at.isoformat(),
            }
            for m in session.messages.order_by("created_at")
        ]

        avatar_url = None
        try:
            if getattr(bot, "bot_avatar", None):
                if bot.bot_avatar:
                    avatar_url = request.build_absolute_uri(bot.bot_avatar.url)
        except Exception:
            avatar_url = None

        return JsonResponse(
            {
                "session_key": session.session_key,
                "messages": messages_payload,
                "lead_captured": session.lead_captured,
                "lead_status": None,
                "lead_confirmed": False,
                "require_contact": False,
                "widget_color": getattr(bot, "widget_color", "#2563eb"),
                "widget_alignment": getattr(bot, "widget_alignment", "right"),
                "brand_name": getattr(bot, "brand_name", "") or bot.name,
                "bot_avatar": avatar_url,
            }
        )

    # Normal chat flow
    WidgetMessage.objects.create(
        session=session,
        sender=MessageSenderChoices.USER,
        content=user_message,
    )

    conversation_messages = session.messages.order_by("created_at")

    try:
        # Ensure we have a lead for this session, and update lifecycle based on incoming message
        lead = ensure_session_lead(bot, session)
        lead, status_changed, confirmed_now = maybe_update_lifecycle_from_message(bot, lead, user_message)

        # Behavior hint: if missing mandatory contact, ask concisely; if just confirmed, close politely
        behavior_hint = None
        has_name = bool((lead.name or "").strip())
        has_email = bool((lead.email or "").strip())
        has_phone = bool((lead.phone or "").strip())
        has_required_contact = bool(has_name and has_email and has_phone)
        if confirmed_now and has_required_contact:
            behavior_hint = (
                "Lead is confirmed. Thank them, say our team will reach out via their contact, and close the chat. "
                "Do not ask further questions."
            )
        elif (lead.extra_data or {}).get("agreed") is True and not has_required_contact:
            behavior_hint = (
                "Before proceeding, ask the visitor to share their name, email, and phone (all are required). "
                "Ask in one short sentence and end with a question."
            )
        elif lead.status == Lead.StatusChoices.CLOSED_LOST and not has_required_contact:
            behavior_hint = (
                "They declined to purchase. Politely say you'll pass their details to the team for a follow-up, "
                "and ask them to share their name, email, and phone in one short sentence ending with a question."
            )

        # If the user asked for certain fields to be included in the email, and we don't have them yet,
        # nudge them to provide the missing ones in one short sentence (only if we don't already have a stronger hint)
        try:
            if behavior_hint is None and lead:
                req = (lead.extra_data or {}).get("email_instructions") or []
                if req:
                    missing: list[str] = []
                    ed = lead.extra_data or {}
                    def has_field(k: str) -> bool:
                        if k == "subjects":
                            return bool(ed.get("subjects"))
                        if k == "board":
                            return bool(ed.get("board"))
                        if k == "class":
                            return bool(ed.get("class"))
                        if k == "agreed_price":
                            return bool(lead.agreed_price)
                        if k == "location":
                            return bool(ed.get("location"))
                        if k == "parent":
                            return bool((lead.role or ed.get("parent_type")))
                        return True
                    for k in req:
                        if not has_field(k):
                            label = {
                                "subjects": "subjects",
                                "board": "board",
                                "class": "class",
                                "agreed_price": "agreed price",
                                "location": "location",
                                "parent": "parent/guardian",
                            }.get(k, k)
                            if label not in missing:
                                missing.append(label)
                    if missing:
                        # Ask for all missing fields in one compact sentence
                        fields_text = ", ".join(missing)
                        behavior_hint = (
                            f"The user asked that the email include specific details. "
                            f"Politely ask for the missing item(s): {fields_text}. "
                            f"Ask in a single short sentence and end with a question."
                        )
        except Exception:
            pass

        bot_reply = generate_bot_reply(bot, conversation_messages, user_message, behavior_hint=behavior_hint)
        bot_reply = sanitize_reply(bot, bot_reply)
        try:
            if lead and lead.initial_price is None:
                quoted = extract_prices(bot_reply)
                if quoted:
                    lead.initial_price = quoted[0]
                    lead.save(update_fields=["initial_price"])
        except Exception:
            pass
    except Exception:
        logger.exception("Error generating reply for widget bot %s", bot.pk)
        bot_reply = (
            "Sorry, I'm having trouble responding right now. Please try again "
            "later or use another contact method on this site."
        )
        AiErrorEvent.objects.create(
            bot_config=bot,
            source=AiErrorSource.WIDGET,
            message="Widget AI error",
        )

    WidgetMessage.objects.create(
        session=session,
        sender=MessageSenderChoices.BOT,
        content=bot_reply,
    )

    # If lead became confirmed during this exchange, notify the business
    try:
        lead = session.leads.order_by("-created_at").first()
        if lead:
            send_business_notification_if_needed(lead)
            send_lost_lead_notification_if_needed(lead)
    except Exception:
        logger.exception("Failed sending business notification for bot %s", bot.pk)

    messages_payload = [
        {
            "sender": m.sender,
            "content": m.content,
            "created_at": m.created_at.isoformat(),
        }
        for m in session.messages.order_by("created_at")
    ]

    # Attach lead status for UI behavior (e.g., contact form + auto-close after confirmation)
    try:
        lead = session.leads.order_by("-created_at").first()
        lead_status = lead.status if lead else None
        # Only treat as confirmed for the widget when confirmed AND has mandatory details (name + email + phone)
        has_required_contact = bool(
            lead and (lead.name or "").strip() and (lead.email or "").strip() and (lead.phone or "").strip()
        )
        lead_confirmed = bool(lead and lead.status == Lead.StatusChoices.CONFIRMED and has_required_contact)
        # Only prompt for contact when lifecycle explicitly marked it as needed
        needs_contact = bool(lead and (lead.extra_data or {}).get("needs_contact") is True)
        require_contact = bool(lead and needs_contact and not has_required_contact)
    except Exception:
        lead_status = None
        lead_confirmed = False
        require_contact = False

    avatar_url = None
    try:
        if getattr(bot, "bot_avatar", None):
            if bot.bot_avatar:
                avatar_url = request.build_absolute_uri(bot.bot_avatar.url)
    except Exception:
        avatar_url = None

    return JsonResponse(
        {
            "session_key": session.session_key,
            "messages": messages_payload,
            "lead_captured": session.lead_captured,
            "lead_status": lead_status,
            "lead_confirmed": lead_confirmed,
            "require_contact": require_contact,
            "widget_color": getattr(bot, "widget_color", "#2563eb"),
            "widget_alignment": getattr(bot, "widget_alignment", "right"),
            "brand_name": getattr(bot, "brand_name", "") or bot.name,
            "bot_avatar": avatar_url,
        }
    )


@csrf_exempt
@require_POST
def widget_lead_api(request: HttpRequest) -> JsonResponse:
    """Public endpoint used by the widget to submit lead contact details."""

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    bot_public_id = (payload.get("bot_public_id") or "").strip()
    session_key = (payload.get("session_key") or "").strip()
    name = (payload.get("name") or "").strip()
    email = (payload.get("email") or "").strip()
    phone = (payload.get("phone") or "").strip()
    role = (payload.get("role") or "").strip()
    budget = (payload.get("budget") or "").strip()
    location = (payload.get("location") or "").strip()

    if not bot_public_id or not session_key:
        return JsonResponse({"error": "bot_public_id and session_key are required."}, status=400)

    try:
        bot = BotConfig.objects.get(public_id=bot_public_id)
    except BotConfig.DoesNotExist:
        return JsonResponse({"error": "Bot not found."}, status=404)

    try:
        session = WidgetSession.objects.get(session_key=session_key, bot_config=bot)
    except WidgetSession.DoesNotExist:
        return JsonResponse({"error": "Session not found."}, status=404)

    if session.lead_captured:
        return JsonResponse({"success": True, "lead_captured": True})

    lead = ensure_session_lead(bot, session)
    if name:
        lead.name = name
    if email:
        lead.email = email
    if phone:
        lead.phone = phone
    if role:
        lead.role = role
    extra = lead.extra_data or {}
    if budget:
        extra["budget"] = budget
    if location:
        extra["location"] = location
    lead.extra_data = extra
    lead.save()

    session.lead_captured = True
    session.save(update_fields=["lead_captured"])

    WidgetMessage.objects.create(
        session=session,
        sender=MessageSenderChoices.BOT,
        content="Thank you, we've received your details and our team will follow up.",
    )

    # Check confirmation logic on contact submission
    try:
        lead, status_changed = maybe_confirm_on_contact_submission(bot, lead)
        if status_changed:
            send_business_notification_if_needed(lead)
        send_lost_lead_notification_if_needed(lead)
    except Exception:
        logger.exception("Lead confirmation evaluation failed for bot %s", bot.pk)

    return JsonResponse(
        {
            "success": True,
            "lead_captured": True,
            "lead_id": lead.pk,
        }
    )


@login_required(login_url="login")
def lead_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """Detail page for a single lead with editable notes and transcript."""

    lead = get_object_or_404(
        Lead.objects.select_related("bot_config", "session").filter(
            bot_config__business__owner=request.user
        ),
        pk=pk,
    )

    if request.method == "POST":
        form = LeadNotesForm(request.POST, instance=lead)
        if form.is_valid():
            form.save()
            messages.success(request, "Lead notes updated.")
            return redirect("lead_detail", pk=lead.pk)
    else:
        form = LeadNotesForm(instance=lead)

    session = lead.session
    messages_qs = session.messages.order_by("created_at") if session else None

    context = {
        "lead": lead,
        "form": form,
        "session": session,
        "messages": messages_qs,
    }
    return render(request, "leads/detail.html", context)


@login_required(login_url="login")
def widget_session_detail(request: HttpRequest, pk: int) -> HttpResponse:
    """View a widget chat session transcript for debugging or follow-up."""
    session = get_object_or_404(
        WidgetSession.objects.select_related("bot_config", "bot_config__business").filter(
            bot_config__business__owner=request.user
        ),
        pk=pk,
    )
    messages_qs = session.messages.order_by("created_at")
    leads = session.leads.all()

    context = {
        "session": session,
        "messages": messages_qs,
        "leads": leads,
    }
    return render(request, "widget/session_detail.html", context)
