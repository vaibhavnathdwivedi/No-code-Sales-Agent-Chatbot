from django import forms

from .models import Business, BotConfig, Lead


class BusinessForm(forms.ModelForm):
    class Meta:
        model = Business
        fields = ["name", "contact_email", "website_url", "is_active"]


class BotConfigForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user", None)
        super().__init__(*args, **kwargs)
        if user is not None:
            self.fields["business"].queryset = Business.objects.filter(owner=user)

    class Meta:
        model = BotConfig
        fields = [
            "business",
            "name",
            "first_message",
            "training_prompt",  # Shown as 'Description' (all training rules + prompt)
            "email_summary_instructions",  # Shown as 'Email summary instructions'
            "status",
            # Widget customization
            "brand_name",
            "widget_color",
            "widget_alignment",
            "bot_avatar",
        ]
        labels = {
            "first_message": "First message",
            "training_prompt": "Description",
            "email_summary_instructions": "Email summary instructions",
            "brand_name": "Brand name (widget header)",
            "widget_color": "Widget color",
            "widget_alignment": "Widget alignment",
            "bot_avatar": "Bot avatar (optional)",
        }
        help_texts = {
            "training_prompt": "Put everything here to train the bot: rules, policies, pricing/negotiation guardrails, confirmation rules/keywords, and any guidance.",
            "email_summary_instructions": "What the business email should include (e.g., decision, agreed item and price, timeline/next steps). Keep it concise.",
            "widget_color": "Primary color for the widget (use a hex color).",
            "widget_alignment": "Choose which side of the screen to dock the widget.",
        }
        widgets = {
            "first_message": forms.Textarea(attrs={"rows": 3}),
            "training_prompt": forms.Textarea(attrs={"rows": 12}),
            "email_summary_instructions": forms.Textarea(attrs={"rows": 6}),
            "widget_color": forms.TextInput(attrs={"type": "color"}),
        }


class LeadNotesForm(forms.ModelForm):
    class Meta:
        model = Lead
        fields = ["notes"]
