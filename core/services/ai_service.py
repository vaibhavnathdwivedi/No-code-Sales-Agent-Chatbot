import os
import json
import logging
import re
import time
import random
from threading import Lock
from typing import Iterable, Sequence

import requests
from collections import deque
from django.conf import settings

from core.models import BotConfig, ChatTestMessage, WidgetMessage

_rate_limit_lock = Lock()
_last_gemini_429_ts = 0.0
_gemini_call_times = deque(maxlen=120)


def build_system_prompt(bot_config: BotConfig) -> str:
    """Build the system prompt that controls bot behavior.

    Uses structured fields on ``BotConfig`` together with any attached
    ``KnowledgeBase`` text content. Falls back to older fields for
    compatibility, but does not depend on a single ``training_prompt``.
    """

    style_rules = [
        "You are a professional sales agent for a specific business.",
        "Style: conversational and human; keep replies brief (1-2 sentences).",
        "Ask exactly one short follow-up question when helpful.",
        "Keep replies under 200 characters when possible. Avoid lists or long explanations.",
        "Use policy notes only as guardrails; do not restate policy text to the user.",
    ]

    parts: list[str] = [
        "You are a sales assistant chatbot for a specific business.",
        "Stay within the provided business, pricing, policy information, and knowledge base.",
        *style_rules[1:],
    ]

    if bot_config.business_description:
        parts.append(f"Business description: {bot_config.business_description.strip()}.")

    # Structured identity + product context
    if getattr(bot_config, "persona_identity", None):
        parts.append("Persona and identity (who you are and how you should sound):")
        parts.append(bot_config.persona_identity.strip())

    if getattr(bot_config, "product_details", None):
        parts.append("Product / service details (what you are selling):")
        parts.append(bot_config.product_details.strip())

    # Simple synchronous "RAG" from KnowledgeBase text_content
    try:
        kb_texts: list[str] = []
        for kb in getattr(bot_config, "knowledge_base_entries", []).all():  # type: ignore[call-arg]
            txt = (kb.text_content or "").strip()
            if txt:
                kb_texts.append(txt)
        if kb_texts:
            kb_joined = "\n\n".join(kb_texts)
            if len(kb_joined) > 10_000:
                kb_joined = kb_joined[:10_000]
            parts.append(
                "Reference knowledge base (use this as factual context; do not dump it back verbatim):"
            )
            parts.append(kb_joined)
    except Exception:
        # RAG is best-effort only; never break replies if loading fails
        pass

    if getattr(bot_config, "sales_rules", None):
        parts.append("Sales and negotiation rules (follow strictly):")
        parts.append(bot_config.sales_rules.strip())

    # Tone guidance: specific guidelines override generic tone mapping
    if getattr(bot_config, "tone_guidelines", None):
        parts.append("Tone and style guidelines:")
        parts.append(bot_config.tone_guidelines.strip())
    else:
        tone = bot_config.tone
        if tone == BotConfig.ToneChoices.FRIENDLY:
            parts.append("Tone: friendly, warm, and approachable.")
        elif tone == BotConfig.ToneChoices.PREMIUM:
            parts.append("Tone: premium, confident, and high-end.")
        else:
            parts.append("Tone: clear and professional.")

    # Pricing and policy guardrails (kept for backward compatibility)
    if bot_config.allow_negotiation:
        parts.append(
            "Negotiation: allowed, but follow the min price and max discount limits."
        )
    else:
        parts.append("Negotiation: not allowed; keep pricing consistent and fair.")

    if bot_config.base_price is not None:
        parts.append(f"Base price: {bot_config.base_price}.")
    if bot_config.min_price is not None:
        parts.append(f"Minimum price: {bot_config.min_price}.")
    if bot_config.max_discount_percent is not None:
        parts.append(f"Maximum discount percent: {bot_config.max_discount_percent}%.")

    if bot_config.policy_notes:
        parts.append(
            "Policy guardrails (do not violate these or make promises outside them): "
        )
        parts.append(bot_config.policy_notes.strip())

    if bot_config.objection_handling:
        parts.append("Objection handling guidelines: ")
        parts.append(bot_config.objection_handling.strip())

    return "\n".join(parts)


def build_conversation_context(
    conversation_messages: Iterable[ChatTestMessage],
) -> str:
    """Serialize recent conversation into a compact text context.

    When using a real LLM, this can be provided as chat history. Here it is
    mostly used for transparency and potential future debugging.
    """

    lines: list[str] = []
    for msg in conversation_messages:
        prefix = "User" if msg.sender == "user" else "Bot"
        lines.append(f"{prefix}: {msg.content}")
    return "\n".join(lines)


def _rule_based_reply(
    bot_config: BotConfig,
    conversation_messages: Sequence[ChatTestMessage],
    user_message: str,
    *,
    behavior_hint: str | None = None,
) -> str:
    """Pure rule-based reply used as the local fallback/placeholder.

    This is the same heuristic logic from earlier phases, kept separate so
    that `call_llm` can defer to it when no real LLM is configured.
    """

    history = list(conversation_messages)
    text = (user_message or "").lower()
    parts: list[str] = []

    # If we received a behavior hint (e.g., ask for contact or specific missing fields),
    # short-circuit with a concise one-sentence ask or close-out message.
    if behavior_hint:
        try:
            if "Lead is confirmed" in behavior_hint:
                return "Thanks! Our team will reach out using your contact details."
            m = re.search(r"missing item\(s\):\s*([^\.]+)", behavior_hint, re.I)
            if m:
                fields_text = m.group(1).strip()
                return f"Could you share your {fields_text}?"
            if "name, email, and phone" in behavior_hint.lower():
                return "Could you please share your name, email, and phone so we can proceed?"
        except Exception:
            pass

    # Pricing and negotiation rules - define these first since they're used in intent detection
    price_keywords = ["price", "cost", "discount", "cheaper", "offer", "deal", "fees", "fee"]
    is_price_question = any(keyword in text for keyword in price_keywords)
    
    # Intent detection (keep very light)
    text_lc = text
    tutor_intent = any(k in text_lc for k in ["tutor", "tuition", "home tutor", "home tuition", "class", "subject"]) and not is_price_question
    demo_intent = any(k in text_lc for k in ["demo", "trial", "sample class"]) or "__hello__" == user_message.strip().lower()
    fees_intent = is_price_question

    # If a single training prompt is configured, use a concise generic reply only when no strong intent matched
    if getattr(bot_config, "training_prompt", None) and not (tutor_intent or demo_intent or fees_intent or matched_objection):
        greeting = "Hello" if bot_config.tone != BotConfig.ToneChoices.FRIENDLY else "Hi"
        tp = (bot_config.training_prompt or "")
        lines = [l.strip() for l in tp.splitlines() if l.strip()]
        first_line = ""
        for l in lines:
            if re.match(r"(?i)^(you\s+are|you’re|internal|negotiation|sales|tone|policy|minimum|\d+\.|-|—|\*|#)", l):
                continue
            first_line = l
            break
        if not first_line:
            first_line = (bot_config.business_description or "").strip() or (getattr(bot_config, "brand_name", "") or bot_config.name or "our services")
        if len(first_line) > 100:
            first_line = first_line[:100].rstrip() + "…"
        if history:
            reply = f"Got it. {first_line if len(first_line)<=60 else ''} What would you like to do next?"
        else:
            reply = f"{greeting}! How can I help with {first_line}?"
        if len(reply) > 220:
            reply = reply[:220].rstrip() + "…"
        return reply

    # Tone / style
    if bot_config.tone == BotConfig.ToneChoices.FRIENDLY:
        greeting = "Hey! "
    elif bot_config.tone == BotConfig.ToneChoices.PREMIUM:
        greeting = "Welcome, and thank you for considering us. "
    else:
        greeting = "Hello. "
    parts.append(greeting)

    if bot_config.business_description:
        parts.append(f"We help with {bot_config.business_description.strip()}. ")

    # Pricing and negotiation rules (moved above intent detection)

    # Objection handling heuristics
    objections = {
        "too expensive": "I totally understand that budget is important.",
        "cant afford": "I understand it needs to fit within your budget.",
        "can't afford": "I understand it needs to fit within your budget.",
        "need time": "Of course, it's good to take your time to decide.",
        "think about it": "It's completely fine to think it over.",
    }
    matched_objection = None
    for phrase, response in objections.items():
        if phrase in text:
            matched_objection = response
            break

    # Negotiation style modifier
    if bot_config.negotiation_style == BotConfig.NegotiationStyleChoices.SOFT:
        empathy_prefix = "I want to make this as comfortable as possible for you. "
    elif bot_config.negotiation_style == BotConfig.NegotiationStyleChoices.FIRM:
        empathy_prefix = "We focus on delivering strong value rather than heavy discounts. "
    else:
        empathy_prefix = "I want to give you a fair, transparent view of our pricing. "

    # Build pricing answer
    if is_price_question:
        if bot_config.base_price is not None:
            parts.append(f"Our typical price starts around {bot_config.base_price}. ")
        else:
            parts.append("Pricing can vary depending on your exact needs. ")

        if bot_config.allow_negotiation:
            if bot_config.max_discount_percent is not None:
                parts.append(
                    f"Depending on the situation, we may be able to offer up to about {bot_config.max_discount_percent}% in savings without compromising on value. "
                )
            else:
                parts.append("We sometimes have flexibility, and we can explore options that work for you. ")

            if bot_config.min_price is not None and bot_config.base_price is not None:
                # Ensure we never suggest going below min_price explicitly.
                parts.append(
                    "We do need to stay within certain limits so that we keep quality high, but I'm happy to explore a configuration that fits your budget. "
                )
        else:
            parts.append("Our pricing is fixed so that every customer gets the same, fair value. ")

    # Objection handling response
    if matched_objection:
        parts.append(empathy_prefix)
        parts.append(matched_objection + " ")
        if bot_config.objection_handling:
            parts.append(
                "Here's how we usually handle this: "
                + bot_config.objection_handling.strip()
                + " "
            )

    # Default guidance or intent-specific follow-up when there is no strong price/objection focus
    if not is_price_question and not matched_objection:
        if tutor_intent or demo_intent:
            # Ask one targeted question to progress the flow
            if bot_config.language == BotConfig.LanguageChoices.HINGLISH:
                parts.append("Kaunsi class aur kaunse subjects ke liye tutor chahiye? ")
            else:
                parts.append("Which class and subjects is this for? ")
        else:
            if history:
                parts.append("Thanks! What would you like to do next? ")
            else:
                parts.append("Could you share a bit more so I can guide you better? ")

    # Policy notes – keep them as guardrails, not promises
    if bot_config.policy_notes:
        pass

    # Language variant
    if bot_config.language == BotConfig.LanguageChoices.HINGLISH:
        parts.append("Aap thoda aur detail share kar sakte hain? ")

    reply = "".join(parts).strip()
    if len(reply) > 220:
        reply = reply[:220].rstrip() + "…"
    return reply


def count_tokens(text: str) -> int:
    """Estimate the number of tokens in a text string.
    
    This is an approximation since we don't have direct access to the tokenizer.
    For Gemini, we'll use a simple heuristic: ~4 characters per token.
    """
    if not text:
        return 0
    return max(1, len(text) // 4)


def call_llm(
    system_prompt: str,
    conversation_context: str,
    user_message: str,
    *,
    bot_config: BotConfig,
    conversation_messages: Sequence[ChatTestMessage],
    message_id: int | None = None,  # Add message_id parameter
    behavior_hint: str | None = None,
) -> tuple[str, dict]:
    """Call Gemini 1.5 Flash with a system prompt and conversation context.

    If the API call fails or the key is missing, falls back to the local rule-based reply.
    
    Returns:
        tuple: (response_text, usage) where usage is a dict with 'input_tokens' and 'output_tokens'
    """
    usage = {'input_tokens': 0, 'output_tokens': 0}
    
    # Count input tokens (system prompt + conversation history + user message)
    input_text = system_prompt + "\n" + conversation_context + "\n" + user_message
    usage['input_tokens'] = count_tokens(input_text)
    
    # Check for Gemini API key
    gemini_key = os.getenv("GEMINI_API_KEY") or getattr(settings, "GEMINI_API_KEY", None)
    if not gemini_key:
        # No Gemini key configured: use local rules
        response = _rule_based_reply(
            bot_config,
            conversation_messages,
            user_message,
            behavior_hint=behavior_hint,
        )
        usage['output_tokens'] = count_tokens(response)
        return response, usage

    # Lightweight global cooldown after a 429 to avoid hammering the API
    global _last_gemini_429_ts, _gemini_call_times
    try:
        with _rate_limit_lock:
            cooldown_left = max(0.0, (_last_gemini_429_ts + 10.0) - time.time())
        if cooldown_left > 0:
            time.sleep(min(cooldown_left, 2.0) + random.uniform(0, 0.25))
    except Exception:
        pass

    # Build the messages payload for Gemini
    # Gemini expects 'contents' with 'role' and 'parts' list
    contents = []
    # System instruction (as first user message for compatibility)
    contents.append({"role": "user", "parts": [{"text": system_prompt}]})
    # Trim conversation history to recent messages to reduce token usage
    _hist = list(conversation_messages)[-6:]
    for msg in _hist:
        role = "user" if msg.sender == "user" else "model"
        contents.append({"role": role, "parts": [{"text": msg.content}]})
    # Current user message
    contents.append({"role": "user", "parts": [{"text": user_message}]})

    # Gemini model configuration – use a stable, officially documented model id
    # See https://ai.google.dev/gemini-api/docs/models for the latest list.
    # "gemini-2.0-flash" is an officially documented text model for the API key flow.
    gemini_model = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")

    headers = {"x-goog-api-key": gemini_key, "Content-Type": "application/json"}

    # Use the v1beta generateContent endpoint which Google’s docs show for Gemini 2.0 Flash
    candidates_http: list[tuple[str, dict]] = [
        (
            f"https://generativelanguage.googleapis.com/v1beta/models/{gemini_model}:generateContent",
            {
                "contents": contents,
                "generationConfig": {
                    "temperature": 0.6,
                    "maxOutputTokens": 90,
                    "topP": 0.9,
                    "topK": 40,
                },
                "safetySettings": [
                    {
                        "category": "HARM_CATEGORY_HARASSMENT",
                        "threshold": "BLOCK_MEDIUM_AND_ABOVE",
                    },
                    {
                        "category": "HARM_CATEGORY_HATE_SPEECH",
                        "threshold": "BLOCK_MEDIUM_AND_ABOVE",
                    },
                    {
                        "category": "HARM_CATEGORY_SEXUALLY_EXPLICIT",
                        "threshold": "BLOCK_MEDIUM_AND_ABOVE",
                    },
                    {
                        "category": "HARM_CATEGORY_DANGEROUS_CONTENT",
                        "threshold": "BLOCK_MEDIUM_AND_ABOVE",
                    },
                ],
            },
        )
    ]

    last_error = None
    for url, payload in candidates_http:
        max_retries = 0
        for attempt in range(max_retries + 1):
            try:
                # Per-minute throttle to avoid 429s
                wait = 0.0
                try:
                    with _rate_limit_lock:
                        now = time.time()
                        max_rpm = int(os.getenv("GEMINI_MAX_RPM", "30"))
                        # drop timestamps older than 60s
                        while _gemini_call_times and (now - _gemini_call_times[0]) > 60:
                            _gemini_call_times.popleft()
                        if len(_gemini_call_times) >= max_rpm:
                            wait = max(0.0, 60 - (now - _gemini_call_times[0])) + random.uniform(0, 0.25)
                except Exception:
                    pass
                if wait > 0:
                    time.sleep(min(wait, 2.5))
                # record this attempt timestamp
                try:
                    with _rate_limit_lock:
                        _gemini_call_times.append(time.time())
                except Exception:
                    pass
                response = requests.post(url, headers=headers, json=payload, timeout=15)
                response.raise_for_status()
                data = response.json()
                
                # Check for errors in response
                if 'error' in data:
                    error_msg = data['error'].get('message', 'Unknown error')
                    if 'quota' in error_msg.lower() or 'rate' in error_msg.lower():
                        if attempt < max_retries:
                            time.sleep(1 * (attempt + 1))  # Exponential backoff
                            continue
                    raise Exception(f"Gemini API error: {error_msg}")
                
                # Process successful response
                if 'candidates' in data and data['candidates']:
                    candidate = data['candidates'][0]
                    if 'content' in candidate and 'parts' in candidate['content']:
                        parts = candidate['content']['parts']
                        if parts and 'text' in parts[0]:
                            response_text = parts[0]['text'].strip()
                            if len(response_text) > 220:
                                response_text = response_text[:220].rstrip() + "…"
                            
                            # Get token usage if available
                            if 'usageMetadata' in data:
                                usage['input_tokens'] = data['usageMetadata'].get('promptTokenCount', usage['input_tokens'])
                                usage['output_tokens'] = data['usageMetadata'].get('candidatesTokenCount', 0)
                            else:
                                usage['output_tokens'] = count_tokens(response_text)
                            
                            return response_text, usage
                
                # If we get here, the response was not as expected
                raise Exception("Unexpected response format from Gemini API")
                
            except requests.HTTPError as e:
                status = getattr(e.response, 'status_code', None)
                if status == 429 and attempt < max_retries:
                    # Exponential backoff for rate limits
                    try:
                        with _rate_limit_lock:
                            _last_gemini_429_ts = time.time()
                    except Exception:
                        pass
                    time.sleep((2 ** attempt) + random.uniform(0, 0.4))
                    continue
                logger = logging.getLogger(__name__)
                if status == 429:
                    try:
                        with _rate_limit_lock:
                            _last_gemini_429_ts = time.time()
                    except Exception:
                        pass
                    logger.info("Rate limited by Gemini API. Cooling down.")
                elif status == 404:
                    logger.warning("Gemini model or endpoint not found. Check your GEMINI_MODEL setting.")
                else:
                    logger.info(f"Gemini API error ({status}): {str(e)}")
                last_error = e
                break  # Exit retry loop on HTTP errors
                
            except Exception as e:
                logger = logging.getLogger(__name__)
                logger.info(f"Gemini API call failed: {str(e)}")
                last_error = e
                if attempt == max_retries:  # Only break after last attempt
                    break
                time.sleep(1)  # Small delay before retry

    # All attempts failed
    logger = logging.getLogger(__name__)
    if last_error:
        logger.info("All Gemini API attempts failed. Last error: %s", str(last_error))
    else:
        logger.info("All Gemini API attempts failed with no specific error")
    
    try:
        # Fall back to rule-based reply
        response = _rule_based_reply(
            bot_config,
            conversation_messages,
            user_message,
            behavior_hint=behavior_hint,
        )
        usage['output_tokens'] = count_tokens(response)
        return response, usage
        
    except Exception as e:
        logger.error("Rule-based fallback also failed: %s", str(e))
        # Last resort: return a generic response
        return "I'm having trouble connecting to the AI service. Please try again in a moment.", usage


def generate_bot_reply(
    bot_config: BotConfig,
    conversation_messages: Iterable[ChatTestMessage],
    user_message: str,
    *,
    behavior_hint: str | None = None,
) -> str:
    """Entry point used throughout the app to obtain a bot reply.

    This function prepares the system prompt and conversation context, then
    delegates to `call_llm`, which currently uses the local rule-based
    implementation but can later be wired to a real LLM.
    """

    history = list(conversation_messages)
    system_prompt = build_system_prompt(bot_config)
    if behavior_hint:
        system_prompt = system_prompt + "\nAssistant behavior hint (follow strictly, keep it brief): " + behavior_hint.strip()
    conversation_context = build_conversation_context(history)
    reply_text, _usage = call_llm(
        system_prompt,
        conversation_context,
        user_message,
        bot_config=bot_config,
        conversation_messages=history,
        behavior_hint=behavior_hint,
    )
    return reply_text


def summarize_for_email(
    bot_config: BotConfig,
    messages: Sequence[WidgetMessage],
    extra_instructions: str | None = None,
) -> str:
    """Return a concise business-ready summary of a widget chat.

    Uses Gemini when configured; otherwise falls back to a brief heuristic.
    """
    history = list(messages)
    # Build a summarization-focused system prompt
    sys_parts: list[str] = [
        "You are a professional sales assistant generating an internal summary after a chat.",
        "Write 4-6 short bullet points (one line each).",
        "Focus on: user goal, objections, decision (agreed/declined), agreed item/price, timeline/next steps.",
        "Keep it crisp and professional. No emojis.",
    ]
    if extra_instructions:
        sys_parts.append("Custom summary preferences: " + extra_instructions.strip())

    system_prompt = "\n".join(sys_parts)
    # Reuse conversation serializer (WidgetMessage has same fields we need)
    conversation_context = build_conversation_context(history)  # type: ignore[arg-type]
    try:
        summary, _usage = call_llm(
            system_prompt,
            conversation_context,
            "Summarize the conversation above for a business handoff email.",
            bot_config=bot_config,
            conversation_messages=history,  # type: ignore[arg-type]
        )
        return summary.strip()
    except Exception:
        pass

    # Fallback: compact heuristic summary
    lines: list[str] = []
    # Outcome guess
    text = "\n".join([m.content.lower() for m in history[-8:]])
    outcome = "agreed" if any(k in text for k in ["deal", "yes", "book", "subscribe", "purchase"]) else ("declined" if any(k in text for k in ["no", "not interested", "too expensive"]) else "undecided")
    lines.append(f"• Outcome: {outcome}.")
    # Price guess
    import re
    prices = re.findall(r"(?:\b|₹|\$)(\d+[\d,]*\.?\d*)", "\n".join(m.content for m in history[-12:]))
    if prices:
        lines.append(f"• Discussed price(s): {', '.join(prices[-3:])}.")
    # Recent user ask
    last_user = next((m.content for m in reversed(history) if getattr(m, "sender", "user") == "user"), None)
    if last_user:
        if len(last_user) > 140:
            last_user = last_user[:140].rstrip() + "…"
        lines.append(f"• Key request: {last_user}")
    if bot_config.base_price is not None:
        lines.append(f"• Reference price: {bot_config.base_price} (if applicable).")
    lines.append("• Next steps: our team will reach out using the provided contact.")
    return "\n".join(lines)
