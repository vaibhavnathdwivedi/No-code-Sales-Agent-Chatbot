from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("analytics/", views.analytics_overview, name="analytics_overview"),

    path("businesses/", views.business_list, name="business_list"),
    path("businesses/create/", views.business_create, name="business_create"),
    path("businesses/<int:pk>/", views.business_detail, name="business_detail"),
    path("businesses/<int:pk>/edit/", views.business_edit, name="business_edit"),

    path("bots/", views.bot_list, name="bot_list"),
    path("bots/create/", views.bot_create, name="bot_create"),
    path("bots/<int:pk>/", views.bot_detail, name="bot_detail"),
    path("bots/<int:pk>/edit/", views.bot_edit, name="bot_edit"),
    path("bots/<int:pk>/leads/", views.bot_leads, name="bot_leads"),
    path("bots/<int:pk>/test/", views.bot_test_console, name="bot_test_console"),
    path(
        "bots/<int:pk>/set-status/<str:status>/",
        views.bot_set_status,
        name="bot_set_status",
    ),

    path(
        "api/bots/<int:pk>/test-message/",
        views.bot_test_message_api,
        name="bot_test_message_api",
    ),

    # Public widget APIs
    path("api/widget/chat/", views.widget_chat_api, name="widget_chat_api"),
    path("api/widget/lead/", views.widget_lead_api, name="widget_lead_api"),

    # Lead and session detail
    path("leads/<int:pk>/", views.lead_detail, name="lead_detail"),
    path("widget-sessions/<int:pk>/", views.widget_session_detail, name="widget_session_detail"),
]
