"""
AI reply service for the chatbot.

Supported providers (set AI_PROVIDER in .env):
- "gemini": Google Gemini API (official google-genai SDK)
- "echo":   Simple offline reply for testing without an API key
"""

import json
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings
from google import genai
from pydantic import BaseModel, Field, ValidationError


# ---------------------------------------------------------------------------
# Prompt instructions
# ---------------------------------------------------------------------------

CLARIFICATION_INSTRUCTIONS = """

Requirement clarification rules:
- Determine if the user is describing, requesting, or refining a project/product/feature requirement (set is_requirement_request=true). For greetings or general factual questions (unless already clarifying a requirement), set is_requirement_request=false.
- Extract all known requirement details into collected_requirements as clean key-value pairs (e.g., project_type, target_users, features, tech_stack, timeline, budget, design_style). Include previously collected details and update/add any new details from the user's latest message.
- List any still-missing essential details in missing_fields (e.g., ["target_users", "core_features"]).
- If essential details are missing:
  - set needs_clarification=true
  - put 2 to 4 short specific follow-up questions in clarification_questions
  - write a friendly reply asking those questions (do NOT jump ahead to a final implementation plan yet).
- If all essential details are present (missing_fields is empty):
  - set needs_clarification=false
  - set clarification_questions=[]
  - provide the complete final answer in reply based on the collected requirements.
- Never re-ask details that are already present in collected_requirements or earlier messages.
"""

STREAMING_CLARIFICATION_INSTRUCTIONS = """

If the user's request is a project/feature requirement with missing essential details
(and earlier messages do not already provide them), ask 2 to 4 short numbered
clarification questions before giving a full plan. Once sufficient details are
collected, answer based on all gathered requirements. For greetings or general
factual questions, answer directly and briefly.
"""

STATE_ANALYSIS_INSTRUCTIONS = """
Analyze the latest user message and assistant reply along with the current
requirement state. Return structured JSON capturing:
- is_requirement_request: true if this conversation turn is about building, planning,
  or refining a project/feature requirement; false for greetings or general Q&A.
- collected_requirements: updated key-value dictionary merging previous requirements
  with any new or updated details from the user's message.
- missing_fields: essential requirement details that are still missing or unclear.
  Return [] if sufficient info has been collected.
- needs_clarification: true if the assistant asked follow-up clarification questions
  or essential details are still missing; false otherwise.
- clarification_questions: exact concise questions asked when needs_clarification
  is true; [] otherwise.
"""


# ---------------------------------------------------------------------------
# Errors and response models
# ---------------------------------------------------------------------------

class AIServiceError(Exception):
    """Raised when the AI provider fails, times out, or is not configured."""


class ClarificationOutput(BaseModel):
    is_requirement_request: bool = Field(
        default=False,
        description='True when the user is giving or updating a project/feature requirement.',
    )
    collected_requirements: dict[str, Any] = Field(
        default_factory=dict,
        description='All known requirement details collected so far as key-value pairs.',
    )
    missing_fields: list[str] = Field(
        default_factory=list,
        description='Essential details still missing or unclear. Empty when ready.',
    )
    needs_clarification: bool = Field(
        description='True if essential info is missing; otherwise False.'
    )
    reply: str = Field(
        description='Clarification prompt if needed, or the complete final answer.'
    )
    clarification_questions: list[str] = Field(
        default_factory=list,
        description='2 to 4 short questions when needs_clarification is True.',
    )


class RequirementStateOutput(BaseModel):
    is_requirement_request: bool = Field(default=False)
    collected_requirements: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    needs_clarification: bool = Field(default=False)
    clarification_questions: list[str] = Field(default_factory=list)


@dataclass
class ChatReplyResult:
    reply: str
    needs_clarification: bool = False
    clarification_questions: list[str] = field(default_factory=list)
    is_requirement_request: bool = False
    collected_requirements: dict[str, Any] = field(default_factory=dict)
    missing_fields: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Gemini client and request helpers
# ---------------------------------------------------------------------------

# Cache one client per API key to avoid reopening connections on every message.
_cached_clients = {}


def _get_gemini_client():
    api_key = settings.GEMINI_API_KEY.strip()
    if not api_key:
        raise AIServiceError(
            'GEMINI_API_KEY is missing in .env '
            '(or set AI_PROVIDER=echo for offline testing).'
        )

    if api_key not in _cached_clients:
        _cached_clients[api_key] = genai.Client(api_key=api_key)

    return _cached_clients[api_key]


def _format_requirement_state_context(requirement_state=None):
    """Build a short context block describing the current conversation's requirement state."""
    if not requirement_state:
        return ''

    status = requirement_state.get('requirement_status', 'idle')
    summary = requirement_state.get('requirement_summary') or {}
    missing = requirement_state.get('missing_fields') or []

    if status == 'idle' and not summary and not missing:
        return ''

    return (
        '\n\nCurrent tracked requirement state:\n'
        f'- status: {status}\n'
        f'- collected_requirements: {json.dumps(summary, ensure_ascii=False)}\n'
        f'- missing_fields: {json.dumps(missing, ensure_ascii=False)}'
    )


def _format_history_for_gemini(user_message, history=None):
    """Convert saved messages into the step format Gemini expects."""
    steps = []

    for msg in history or []:
        role = msg.get('role')
        content = (msg.get('content') or '').strip()
        if not content:
            continue

        if role == 'user':
            steps.append({'type': 'user_input', 'content': [{'type': 'text', 'text': content}]})
        elif role == 'assistant':
            steps.append({'type': 'model_output', 'content': [{'type': 'text', 'text': content}]})

    if not steps:
        return user_message

    steps.append({'type': 'user_input', 'content': [{'type': 'text', 'text': user_message}]})
    return steps


def _build_gemini_request(
    user_message,
    history=None,
    stream=False,
    use_clarification=False,
    requirement_state=None,
):
    """Prepare keyword arguments for client.interactions.create()."""
    request = {
        'model': settings.AI_MODEL or 'gemini-3.5-flash-lite',
        'input': _format_history_for_gemini(user_message, history),
        'generation_config': {
            'max_output_tokens': settings.AI_MAX_OUTPUT_TOKENS,
        },
        'timeout': int(getattr(settings, 'AI_REQUEST_TIMEOUT_SECONDS', 30)),
    }

    system_prompt = (settings.AI_SYSTEM_PROMPT or '').strip()
    state_context = _format_requirement_state_context(requirement_state)

    if stream:
        request['stream'] = True
        if getattr(settings, 'AI_CLARIFICATION_ENABLED', True):
            system_prompt = f'{system_prompt}{STREAMING_CLARIFICATION_INSTRUCTIONS}'.strip()
        system_prompt = f'{system_prompt}{state_context}'.strip()
    elif use_clarification:
        system_prompt = f'{system_prompt}{CLARIFICATION_INSTRUCTIONS}{state_context}'.strip()
        request['response_format'] = {
            'type': 'text',
            'mime_type': 'application/json',
            'schema': ClarificationOutput.model_json_schema(),
        }
    else:
        system_prompt = f'{system_prompt}{state_context}'.strip()

    if system_prompt:
        request['system_instruction'] = system_prompt

    return request


def _echo_text(user_message, history=None):
    turn_count = len(history or [])
    return f'[Template:echo] Received: "{user_message}" (history messages: {turn_count})'


def _clean_string_list(items):
    return [str(item).strip() for item in (items or []) if str(item).strip()]


def _clean_dict(data):
    cleaned = {}
    for key, value in (data or {}).items():
        clean_key = str(key).strip()
        if not clean_key or value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, (list, dict)) and not value:
            continue
        cleaned[clean_key] = value
    return cleaned


# ---------------------------------------------------------------------------
# Internal Gemini calls
# ---------------------------------------------------------------------------

def _call_gemini(user_message, history=None, use_clarification=True, requirement_state=None):
    client = _get_gemini_client()
    request = _build_gemini_request(
        user_message,
        history=history,
        stream=False,
        use_clarification=use_clarification,
        requirement_state=requirement_state,
    )

    try:
        interaction = client.interactions.create(**request)
    except Exception as exc:
        raise AIServiceError(f'Gemini API request failed: {exc}') from exc

    if use_clarification and getattr(interaction, 'status', None) == 'incomplete':
        raise AIServiceError(
            'Gemini response was cut off before finishing JSON output. '
            'Increase AI_MAX_OUTPUT_TOKENS in .env and try again.'
        )

    raw_text = (interaction.output_text or '').strip()
    if not raw_text:
        raise AIServiceError('Gemini API returned an empty response.')

    if not use_clarification:
        return ChatReplyResult(reply=raw_text)

    try:
        parsed = ClarificationOutput.model_validate_json(raw_text)
    except ValidationError as exc:
        raise AIServiceError(f'Gemini returned invalid JSON: {exc}') from exc

    reply_text = parsed.reply.strip()
    if not reply_text:
        raise AIServiceError('Gemini returned an empty reply.')

    missing_fields = _clean_string_list(parsed.missing_fields)
    questions = _clean_string_list(parsed.clarification_questions)
    needs_clarification = bool(parsed.needs_clarification or missing_fields)

    return ChatReplyResult(
        reply=reply_text,
        needs_clarification=needs_clarification,
        clarification_questions=questions if needs_clarification else [],
        is_requirement_request=bool(parsed.is_requirement_request),
        collected_requirements=_clean_dict(parsed.collected_requirements),
        missing_fields=missing_fields,
    )


def _stream_gemini(user_message, history=None, requirement_state=None):
    client = _get_gemini_client()
    request = _build_gemini_request(
        user_message,
        history=history,
        stream=True,
        requirement_state=requirement_state,
    )

    try:
        stream = client.interactions.create(**request)
        got_text = False

        for event in stream:
            if getattr(event, 'event_type', None) != 'step.delta':
                continue

            delta = getattr(event, 'delta', None)
            if getattr(delta, 'type', None) != 'text':
                continue

            text = getattr(delta, 'text', '') or ''
            if text:
                got_text = True
                yield text
    except AIServiceError:
        raise
    except Exception as exc:
        raise AIServiceError(f'Gemini streaming failed: {exc}') from exc

    if not got_text:
        raise AIServiceError('Gemini returned an empty stream.')


# ---------------------------------------------------------------------------
# Public functions used by views.py
# ---------------------------------------------------------------------------

def generate_chat_result(user_message, history=None, requirement_state=None):
    """Return a ChatReplyResult (reply + clarification + updated requirement state)."""
    provider = settings.AI_PROVIDER.lower().strip()

    if provider == 'gemini':
        use_clarification = bool(getattr(settings, 'AI_CLARIFICATION_ENABLED', True))
        return _call_gemini(
            user_message,
            history,
            use_clarification=use_clarification,
            requirement_state=requirement_state,
        )

    if provider == 'echo':
        return ChatReplyResult(reply=_echo_text(user_message, history))

    raise AIServiceError(f'Unsupported AI_PROVIDER "{provider}". Use "gemini" or "echo".')


def generate_reply(user_message, history=None, requirement_state=None):
    """Return only the reply text string."""
    return generate_chat_result(user_message, history, requirement_state=requirement_state).reply


def stream_chat_chunks(user_message, history=None, requirement_state=None):
    """Yield reply text chunks one by one for real-time SSE streaming."""
    provider = settings.AI_PROVIDER.lower().strip()

    if provider == 'gemini':
        yield from _stream_gemini(user_message, history, requirement_state=requirement_state)
        return

    if provider == 'echo':
        words = _echo_text(user_message, history).split(' ')
        for index, word in enumerate(words):
            yield word if index == len(words) - 1 else f'{word} '
        return

    raise AIServiceError(f'Unsupported AI_PROVIDER "{provider}". Use "gemini" or "echo".')


def analyze_requirement_state(user_message, assistant_reply, history=None, requirement_state=None):
    """Extract updated requirement state and clarification metadata after a streamed reply."""
    provider = settings.AI_PROVIDER.lower().strip()
    if provider != 'gemini' or not getattr(settings, 'AI_CLARIFICATION_ENABLED', True):
        return ChatReplyResult(reply=assistant_reply)

    client = _get_gemini_client()
    state_context = _format_requirement_state_context(requirement_state)
    prompt_input = (
        f'Latest user message:\n{user_message}\n\n'
        f'Latest assistant reply:\n{assistant_reply}'
    )
    request = {
        'model': settings.AI_MODEL or 'gemini-3.5-flash-lite',
        'input': _format_history_for_gemini(prompt_input, history),
        'system_instruction': f'{STATE_ANALYSIS_INSTRUCTIONS}{state_context}'.strip(),
        'response_format': {
            'type': 'text',
            'mime_type': 'application/json',
            'schema': RequirementStateOutput.model_json_schema(),
        },
        'generation_config': {'max_output_tokens': 1024},
        'timeout': int(getattr(settings, 'AI_REQUEST_TIMEOUT_SECONDS', 30)),
    }

    try:
        interaction = client.interactions.create(**request)
        raw_text = (interaction.output_text or '').strip()
        if not raw_text:
            return ChatReplyResult(reply=assistant_reply)
        parsed = RequirementStateOutput.model_validate_json(raw_text)
    except Exception:
        # Non-blocking fallback: never fail a completed stream just because state extraction failed.
        return ChatReplyResult(reply=assistant_reply)

    missing_fields = _clean_string_list(parsed.missing_fields)
    questions = _clean_string_list(parsed.clarification_questions)
    needs_clarification = bool(parsed.needs_clarification or missing_fields)

    return ChatReplyResult(
        reply=assistant_reply,
        needs_clarification=needs_clarification,
        clarification_questions=questions if needs_clarification else [],
        is_requirement_request=bool(parsed.is_requirement_request),
        collected_requirements=_clean_dict(parsed.collected_requirements),
        missing_fields=missing_fields,
    )
