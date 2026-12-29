"""
AI reply service for the chatbot.

Supported providers (set AI_PROVIDER in .env):
- "gemini": Google Gemini API (official google-genai SDK)
- "echo":   Simple offline reply for testing without an API key
"""

from dataclasses import dataclass, field

from django.conf import settings
from google import genai
from pydantic import BaseModel, Field, ValidationError


# ---------------------------------------------------------------------------
# Prompt instructions
# ---------------------------------------------------------------------------

CLARIFICATION_INSTRUCTIONS = """

Clarification rules:
- Check if the user's request is missing important details or is unclear.
- If details are missing (and not already in the conversation history),
  set needs_clarification=true, list 2 to 4 short specific questions in
  clarification_questions, and write a friendly reply containing them.
- If the request is already clear (or answered in earlier messages),
  set needs_clarification=false, clarification_questions=[], and give
  the complete final answer in reply.
- Do not ask clarification questions for greetings, factual questions, or clear requests.
"""

STREAMING_CLARIFICATION_INSTRUCTIONS = """

If the user's request is vague or missing essential details (and earlier messages
do not provide them), ask 2 to 4 short numbered clarification questions first.
For greetings, factual questions, or clear requests, answer directly and briefly.
"""


# ---------------------------------------------------------------------------
# Errors and response models
# ---------------------------------------------------------------------------

class AIServiceError(Exception):
    """Raised when the AI provider fails, times out, or is not configured."""


class ClarificationOutput(BaseModel):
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


@dataclass
class ChatReplyResult:
    reply: str
    needs_clarification: bool = False
    clarification_questions: list[str] = field(default_factory=list)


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

    # For a single message with no history, send plain text directly.
    if not steps:
        return user_message

    steps.append({'type': 'user_input', 'content': [{'type': 'text', 'text': user_message}]})
    return steps


def _build_gemini_request(user_message, history=None, stream=False, use_clarification=False):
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

    if stream:
        request['stream'] = True
        if getattr(settings, 'AI_CLARIFICATION_ENABLED', True):
            system_prompt = f'{system_prompt}{STREAMING_CLARIFICATION_INSTRUCTIONS}'.strip()
    elif use_clarification:
        system_prompt = f'{system_prompt}{CLARIFICATION_INSTRUCTIONS}'.strip()
        request['response_format'] = {
            'type': 'text',
            'mime_type': 'application/json',
            'schema': ClarificationOutput.model_json_schema(),
        }

    if system_prompt:
        request['system_instruction'] = system_prompt

    return request


def _echo_text(user_message, history=None):
    turn_count = len(history or [])
    return f'[Template:echo] Received: "{user_message}" (history messages: {turn_count})'


# ---------------------------------------------------------------------------
# Internal Gemini calls
# ---------------------------------------------------------------------------

def _call_gemini(user_message, history=None, use_clarification=True):
    client = _get_gemini_client()
    request = _build_gemini_request(
        user_message,
        history=history,
        stream=False,
        use_clarification=use_clarification,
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

    questions = [q.strip() for q in parsed.clarification_questions if q.strip()]
    return ChatReplyResult(
        reply=reply_text,
        needs_clarification=parsed.needs_clarification,
        clarification_questions=questions if parsed.needs_clarification else [],
    )


def _stream_gemini(user_message, history=None):
    client = _get_gemini_client()
    request = _build_gemini_request(user_message, history=history, stream=True)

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

def generate_chat_result(user_message, history=None):
    """Return a ChatReplyResult (reply + optional clarification questions)."""
    provider = settings.AI_PROVIDER.lower().strip()

    if provider == 'gemini':
        use_clarification = bool(getattr(settings, 'AI_CLARIFICATION_ENABLED', True))
        return _call_gemini(user_message, history, use_clarification=use_clarification)

    if provider == 'echo':
        return ChatReplyResult(reply=_echo_text(user_message, history))

    raise AIServiceError(f'Unsupported AI_PROVIDER "{provider}". Use "gemini" or "echo".')


def generate_reply(user_message, history=None):
    """Return only the reply text string."""
    return generate_chat_result(user_message, history).reply


def stream_chat_chunks(user_message, history=None):
    """Yield reply text chunks one by one for real-time SSE streaming."""
    provider = settings.AI_PROVIDER.lower().strip()

    if provider == 'gemini':
        yield from _stream_gemini(user_message, history)
        return

    if provider == 'echo':
        words = _echo_text(user_message, history).split(' ')
        for index, word in enumerate(words):
            yield word if index == len(words) - 1 else f'{word} '
        return

    raise AIServiceError(f'Unsupported AI_PROVIDER "{provider}". Use "gemini" or "echo".')
