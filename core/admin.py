from django.contrib import admin

from .models import (
    Business,
    BotConfig,
    ChatTestSession,
    ChatTestMessage,
    WidgetSession,
    WidgetMessage,
    Lead,
    AiErrorEvent,
    KnowledgeBase,
    WebhookIntegration,
)


@admin.register(Business)
class BusinessAdmin(admin.ModelAdmin):
    list_display = ("name", "contact_email", "website_url", "is_active", "created_at")
    search_fields = ("name", "contact_email", "website_url")
    list_filter = ("is_active",)


@admin.register(BotConfig)
class BotConfigAdmin(admin.ModelAdmin):
    list_display = ("name", "business", "status", "tone", "language", "created_at")
    list_filter = ("status", "tone", "language", "business")
    search_fields = ("name", "business__name", "public_id")


@admin.register(ChatTestSession)
class ChatTestSessionAdmin(admin.ModelAdmin):
    list_display = ("id", "bot_config", "created_at")
    list_filter = ("bot_config",)


@admin.register(ChatTestMessage)
class ChatTestMessageAdmin(admin.ModelAdmin):
    list_display = ("id", "session", "sender", "created_at")
    list_filter = ("sender", "session__bot_config")


@admin.register(WidgetSession)
class WidgetSessionAdmin(admin.ModelAdmin):
    list_display = ("session_key", "bot_config", "lead_captured", "created_at", "updated_at")
    list_filter = ("bot_config", "lead_captured")


@admin.register(WidgetMessage)
class WidgetMessageAdmin(admin.ModelAdmin):
    list_display = ("id", "session", "sender", "created_at")
    list_filter = ("sender", "session__bot_config")


@admin.register(Lead)
class LeadAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "bot_config",
        "status",
        "name",
        "email",
        "phone",
        "agreed_price",
        "confirmation_source",
        "confirmed_at",
        "created_at",
    )
    list_filter = ("bot_config", "status", "confirmation_source", "negotiated")
    search_fields = ("name", "email", "phone", "role", "notes")


@admin.register(AiErrorEvent)
class AiErrorEventAdmin(admin.ModelAdmin):
    list_display = ("id", "bot_config", "source", "created_at")
    list_filter = ("source", "bot_config")


@admin.register(KnowledgeBase)
class KnowledgeBaseAdmin(admin.ModelAdmin):
    list_display = ("id", "bot_config")
    list_filter = ("bot_config",)


@admin.register(WebhookIntegration)
class WebhookIntegrationAdmin(admin.ModelAdmin):
    list_display = ("id", "bot", "event_type", "is_active")
    list_filter = ("bot", "event_type", "is_active")
