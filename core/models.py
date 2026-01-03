import uuid

from django.conf import settings
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver


class Business(models.Model):
    name = models.CharField(max_length=255)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="businesses",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    contact_email = models.EmailField(blank=True, null=True)
    website_url = models.URLField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    is_active = models.BooleanField(default=True)

    def __str__(self) -> str:  # pragma: no cover - simple representation
        return self.name


def generate_public_id() -> str:
    """Generate a non-guessable public identifier for bots and widget usage."""
    return uuid.uuid4().hex


class BotConfig(models.Model):
    class ToneChoices(models.TextChoices):
        FRIENDLY = "friendly", "Friendly"
        FORMAL = "formal", "Formal"
        PREMIUM = "premium", "Premium"

    class LanguageChoices(models.TextChoices):
        EN = "en", "English"
        HINGLISH = "hinglish", "Hinglish"

    class NegotiationStyleChoices(models.TextChoices):
        SOFT = "soft", "Soft"
        BALANCED = "balanced", "Balanced"
        FIRM = "firm", "Firm"

    class StatusChoices(models.TextChoices):
        DRAFT = "draft", "Draft"
        TESTING = "testing", "Testing"
        APPROVED = "approved", "Approved"
        DISABLED = "disabled", "Disabled"

    class WidgetAlignmentChoices(models.TextChoices):
        LEFT = "left", "Left"
        RIGHT = "right", "Right"

    business = models.ForeignKey("Business", related_name="bot_configs", on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    first_message = models.TextField(blank=True, help_text="Opening greeting sent when chat opens.")
    training_prompt = models.TextField(blank=True, help_text="Single detailed instruction prompt for the bot.")
    persona_identity = models.TextField(blank=True)
    product_details = models.TextField(blank=True)
    sales_rules = models.TextField(blank=True)
    tone_guidelines = models.TextField(blank=True)
    business_description = models.TextField(blank=True)
    base_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    min_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    max_discount_percent = models.PositiveIntegerField(null=True, blank=True)
    tone = models.CharField(max_length=20, choices=ToneChoices.choices, default=ToneChoices.FRIENDLY)
    language = models.CharField(max_length=20, choices=LanguageChoices.choices, default=LanguageChoices.EN)
    faq = models.TextField(blank=True, help_text="Optional FAQ or Q&A style content")
    negotiation_style = models.CharField(
        max_length=20,
        choices=NegotiationStyleChoices.choices,
        default=NegotiationStyleChoices.BALANCED,
    )
    allow_negotiation = models.BooleanField(default=True)
    policy_notes = models.TextField(
        blank=True,
        help_text="Things the bot must not do: e.g., no refunds promises, no fake guarantees.",
    )
    objection_handling = models.TextField(
        blank=True,
        help_text="Structured notes about how to handle common objections.",
    )
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.DRAFT,
    )
    public_id = models.CharField(max_length=32, unique=True, default=generate_public_id, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Email templates and summary instructions for business notifications
    email_summary_instructions = models.TextField(
        blank=True,
        help_text="Optional instructions for how the AI should summarize the conversation for business handoff.",
    )
    confirmed_email_subject_template = models.CharField(
        max_length=200,
        blank=True,
        help_text="Subject template for confirmed lead emails. Placeholders: {lead_name}, {bot_name}, {agreed_price}.",
    )
    confirmed_email_body_template = models.TextField(
        blank=True,
        help_text=(
            "Body template for confirmed lead emails. Available placeholders: {bot_name}, {business_name},"
            " {status}, {confirmed_at}, {lead_name}, {lead_email}, {lead_phone}, {lead_role}, {lead_budget}, {lead_location},"
            " {initial_price}, {agreed_price}, {negotiated}, {confirmation_summary}, {discount_vs_initial}, {discount_vs_base}, {summary}."
        ),
    )
    lost_email_subject_template = models.CharField(
        max_length=200,
        blank=True,
        help_text="Subject template for lost lead emails. Placeholders: {bot_name}, {lost_reason}.",
    )
    lost_email_body_template = models.TextField(
        blank=True,
        help_text=(
            "Body template for lost lead emails. Available placeholders: {bot_name}, {business_name}, {status},"
            " {lead_name}, {lead_email}, {lead_phone}, {initial_price}, {agreed_price}, {negotiated}, {lost_reason}, {summary}."
        ),
    )

    widget_color = models.CharField(max_length=20, default="#2563eb")
    widget_alignment = models.CharField(
        max_length=10,
        choices=WidgetAlignmentChoices.choices,
        default=WidgetAlignmentChoices.RIGHT,
    )
    bot_avatar = models.ImageField(upload_to="bot_avatars/", null=True, blank=True)
    brand_name = models.CharField(max_length=255, blank=True)

    def __str__(self) -> str:  # pragma: no cover - simple representation
        return f"{self.name} ({self.business.name})"


class ChatTestSession(models.Model):
    bot_config = models.ForeignKey(BotConfig, related_name="test_sessions", on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:  # pragma: no cover - simple representation
        return f"TestSession #{self.pk} - {self.bot_config.name}"


class MessageSenderChoices(models.TextChoices):
    USER = "user", "User"
    BOT = "bot", "Bot"


class ChatTestMessage(models.Model):
    session = models.ForeignKey(ChatTestSession, related_name="messages", on_delete=models.CASCADE)
    sender = models.CharField(max_length=10, choices=MessageSenderChoices.choices)
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:  # pragma: no cover - simple representation
        return f"{self.sender} message in session {self.session_id}"


class WidgetSession(models.Model):
    bot_config = models.ForeignKey(BotConfig, related_name="widget_sessions", on_delete=models.CASCADE)
    session_key = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    lead_captured = models.BooleanField(default=False)

    def __str__(self) -> str:  # pragma: no cover - simple representation
        return f"WidgetSession {self.session_key} for {self.bot_config.name}"


class WidgetMessage(models.Model):
    session = models.ForeignKey(WidgetSession, related_name="messages", on_delete=models.CASCADE)
    sender = models.CharField(max_length=10, choices=MessageSenderChoices.choices)
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    input_tokens = models.PositiveIntegerField(default=0, help_text="Number of input tokens used")
    output_tokens = models.PositiveIntegerField(default=0, help_text="Number of output tokens generated")

    def __str__(self) -> str:  # pragma: no cover - simple representation
        return f"{self.sender} message in widget session {self.session_id}"
    
    @property
    def total_tokens(self) -> int:
        """Return the total tokens used (input + output)."""
        return self.input_tokens + self.output_tokens
    
    @property
    def estimated_cost(self) -> float:
        """Return the estimated cost in USD based on Gemini 1.5 Flash pricing."""
        # Gemini 1.5 Flash pricing as of 2024: $0.20 per 1M input tokens, $0.60 per 1M output tokens
        input_cost = (self.input_tokens / 1_000_000) * 0.20
        output_cost = (self.output_tokens / 1_000_000) * 0.60
        return round(input_cost + output_cost, 6)  # Round to 6 decimal places


class Lead(models.Model):
    class StatusChoices(models.TextChoices):
        NEW = "new", "New"
        QUALIFIED = "qualified", "Qualified"
        NEGOTIATING = "negotiating", "Negotiating"
        CONFIRMED = "confirmed", "Confirmed"
        ESCALATED = "escalated", "Escalated"
        CLOSED_WON = "closed_won", "Closed – Won"
        CLOSED_LOST = "closed_lost", "Closed – Lost"

    class ConfirmationSourceChoices(models.TextChoices):
        BOT = "bot", "Bot"
        HUMAN = "human", "Human"
        UNKNOWN = "unknown", "Unknown"

    bot_config = models.ForeignKey(BotConfig, related_name="leads", on_delete=models.CASCADE)
    session = models.ForeignKey(
        WidgetSession,
        related_name="leads",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    name = models.CharField(max_length=255, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=20, blank=True)
    notes = models.TextField(blank=True)
    role = models.CharField(
        max_length=100,
        blank=True,
        help_text="Free-form role/type, e.g. customer, vendor, applicant.",
    )
    extra_data = models.JSONField(
        blank=True,
        default=dict,
        help_text="Optional structured details such as budget, service type, location.",
    )
    initial_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="First price discussed with the visitor, if any.",
    )
    agreed_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Price agreed with the visitor, if any.",
    )
    negotiated = models.BooleanField(
        default=False,
        help_text="True if the conversation involved negotiation/discount discussion.",
    )
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.NEW,
    )
    confirmation_source = models.CharField(
        max_length=20,
        choices=ConfirmationSourceChoices.choices,
        default=ConfirmationSourceChoices.UNKNOWN,
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmation_summary = models.TextField(blank=True)
    status_history = models.JSONField(blank=True, default=list)
    status_updated_at = models.DateTimeField(null=True, blank=True)
    notification_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:  # pragma: no cover - simple representation
        if self.name:
            return f"Lead {self.name} for {self.bot_config.name}"
        return f"Lead #{self.pk} for {self.bot_config.name}"


class AiErrorSource(models.TextChoices):
    TEST_CONSOLE = "test_console", "Test console"
    WIDGET = "widget", "Widget"


class AiErrorEvent(models.Model):
    bot_config = models.ForeignKey(
        BotConfig,
        related_name="ai_error_events",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    source = models.CharField(max_length=20, choices=AiErrorSource.choices)
    message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:  # pragma: no cover - simple representation
        name = self.bot_config.name if self.bot_config else "Unknown bot"
        return f"AI error for {name} via {self.source}"


class KnowledgeBase(models.Model):
    bot_config = models.ForeignKey(BotConfig, related_name="knowledge_base_entries", on_delete=models.CASCADE)
    file = models.FileField(upload_to="knowledge_base/")
    text_content = models.TextField(blank=True)

    def __str__(self) -> str:  # pragma: no cover - simple representation
        return f"KnowledgeBase entry for {self.bot_config.name}"


class WebhookIntegration(models.Model):
    class EventTypeChoices(models.TextChoices):
        LEAD_CAPTURED = "LEAD_CAPTURED", "Lead captured"
        LEAD_CONFIRMED = "LEAD_CONFIRMED", "Lead confirmed"

    bot = models.ForeignKey(BotConfig, related_name="webhook_integrations", on_delete=models.CASCADE)
    url = models.URLField()
    event_type = models.CharField(max_length=32, choices=EventTypeChoices.choices)
    is_active = models.BooleanField(default=True)

    def __str__(self) -> str:  # pragma: no cover - simple representation
        return f"Webhook {self.event_type} for {self.bot.name}"


@receiver(post_save, sender=KnowledgeBase)
def extract_knowledge_base_text(sender, instance: KnowledgeBase, created: bool, **kwargs) -> None:
    if not instance.file:
        return
    try:
        name = (instance.file.name or "").lower()
        text = ""
        if name.endswith(".pdf"):
            try:
                from pypdf import PdfReader  # type: ignore[import]
            except Exception:
                return
            try:
                with instance.file.open("rb") as f:
                    reader = PdfReader(f)
                    pieces: list[str] = []
                    for page in getattr(reader, "pages", []):
                        try:
                            extracted = page.extract_text() or ""
                        except Exception:
                            extracted = ""
                        if extracted:
                            pieces.append(extracted)
                    text = "\n".join(pieces)
            except Exception:
                return
        else:
            try:
                with instance.file.open("r", encoding="utf-8", errors="ignore") as f:
                    text = f.read()
            except Exception:
                return
        if not text:
            return
        KnowledgeBase.objects.filter(pk=instance.pk).update(text_content=text)
    except Exception:
        return
