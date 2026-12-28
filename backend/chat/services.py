"""
LLM / Chatbot reply service layer.

Supports:
- 'gemini': Google Gemini API via the official `google-genai` SDK (Interactions API),
            with optional structured clarification workflow.
- 'echo':   Offline placeholder responder for local testing without an API key.
"""

from dataclasses import dataclass, field

from django.conf import settings
from google import genai
from pydantic import BaseModel, Field, ValidationError

CLARIFICATION_SYSTEM_ADDON = (
    '\n\nClarification workflow instructions:\n'
    '- Check whether the user request is missing essential details or is ambiguous.\n'
    '- If essential information is missing and the conversation history does not already provide it, '
    'set needs_clarification=true, ask 2 to 4 brief, specific questions in clarification_questions, '
    'and put a friendly prompt containing those questions in reply.\n'
    '- If the user already has enough detail (either in the current message or from prior turns in '
    'the conversation), set needs_clarification=false, set clarification_questions=[], and provide '
    'the complete, helpful final answer in reply.\n'
    '- Never ask clarification questions for simple greetings, factual questions, or clear requests.'
)


class AIServiceError(Exception):
    """Raised when the configured AI provider fails to produce a reply."""


class ClarificationOutput(BaseModel):
    needs_clarification: bool = Field(
        description=(
            'True when essential information is missing or ambiguous and must be '
            'clarified before providing an accurate final response.'
        )
    )
    reply: str = Field(
        description=(
            'Friendly message asking the clarification questions when needs_clarification '
            'is true; otherwise the complete final response.'
        )
    )
    clarification_questions: list[str] = Field(
        default_factory=list,
        description=(
            '2 to 4 concise, specific clarification questions when needs_clarification is true. '
            'Empty list when false.'
        ),
    )


@dataclass
class ChatReplyResult:
    reply: str
    needs_clarification: bool = False
    clarification_questions: list[str] = field(default_factory=list)


def _build_gemini_input(user_message: str, history: list[dict[str, str]] | None = None):
    """Build Interactions API input from prior conversation messages and latest user text."""
    steps: list[dict] = []
    for item in history or []:
        role = item.get('role')
        content = (item.get('content') or '').strip()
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


def _generate_gemini_reply(
    user_message: str,
    history: list[dict[str, str]] | None = None,
    use_clarification: bool = True,
) -> ChatReplyResult:
    api_key = settings.GEMINI_API_KEY.strip()
    if not api_key:
        raise AIServiceError(
            'GEMINI_API_KEY is not configured. Add it to your .env file '
            '(or set AI_PROVIDER=echo for offline testing).'
        )

    client = genai.Client(api_key=api_key)
    request_kwargs: dict = {
        'model': settings.AI_MODEL or 'gemini-helium',
        'input': _build_gemini_input(user_message=user_message, history=history),
        'generation_config': {
            'max_output_tokens': settings.AI_MAX_OUTPUT_TOKENS,
        },
    }

    system_prompt = (settings.AI_SYSTEM_PROMPT or '').strip()
    if use_clarification:
        request_kwargs['system_instruction'] = f'{system_prompt}{CLARIFICATION_SYSTEM_ADDON}'.strip()
        request_kwargs['response_format'] = {
            'type': 'text',
            'mime_type': 'application/json',
            'schema': ClarificationOutput.model_json_schema(),
        }
    elif system_prompt:
        request_kwargs['system_instruction'] = system_prompt

    try:
        interaction = client.interactions.create(**request_kwargs)
    except Exception as exc:
        raise AIServiceError(f'Gemini API request failed: {exc}') from exc

    if use_clarification and getattr(interaction, 'status', None) == 'incomplete':
        raise AIServiceError(
            'Gemini response was truncated before completing JSON output. '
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
        raise AIServiceError(f'Gemini API returned invalid structured response: {exc}') from exc

    reply_text = parsed.reply.strip()
    questions = [q.strip() for q in parsed.clarification_questions if q.strip()]
    if not reply_text:
        raise AIServiceError('Gemini API returned an empty reply field.')

    return ChatReplyResult(
        reply=reply_text,
        needs_clarification=parsed.needs_clarification,
        clarification_questions=questions if parsed.needs_clarification else [],
    )


def generate_chat_result(
    user_message: str,
    history: list[dict[str, str]] | None = None,
) -> ChatReplyResult:
    """Return a structured reply (including optional clarification questions)."""
    provider = settings.AI_PROVIDER.lower().strip()

    if provider == 'gemini':
        use_clarification = bool(getattr(settings, 'AI_CLARIFICATION_ENABLED', True))
        return _generate_gemini_reply(
            user_message=user_message,
            history=history,
            use_clarification=use_clarification,
        )

    if provider == 'echo':
        turn_count = len(history or [])
        return ChatReplyResult(
            reply=(
                f'[Template:{provider}] Received your message: "{user_message}" '
                f'(history messages: {turn_count})'
            )
        )

    raise AIServiceError(
        f'Unsupported AI_PROVIDER "{provider}". Use "gemini" or "echo".'
    )


def generate_reply(user_message: str, history: list[dict[str, str]] | None = None) -> str:
    """Return only the assistant reply text for the given message and history."""
    return generate_chat_result(user_message=user_message, history=history).reply
