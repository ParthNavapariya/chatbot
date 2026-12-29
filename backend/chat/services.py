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
- Determine if the user is describing, requesting, confirming, or refining a project/product/feature requirement (set is_requirement_request=true). For greetings or general factual questions (unless already clarifying a requirement), set is_requirement_request=false.
- Extract all explicitly stated or confirmed requirement details into collected_requirements as clean key-value pairs (e.g., project_type, target_users, features, tech_stack, timeline, budget, design_style). Always preserve previously confirmed requirements from collected_requirements and ONLY update the keys the user actually changed or confirmed.
- Short contextual replies & numbered options (CRITICAL):
  - Always interpret short replies such as "yes", "no", "ok", "sure", "option 1", "option 2", "1", "2", "the first one", "the second one", "keep the old one", "switch to the new one" using the IMMEDIATELY preceding assistant message, last_clarification_questions, and pending_conflicts.
  - If the previous assistant message asked whether to keep Option 1 (current requirement) or change to Option 2 (new option), and the user replies "yes", "yeah", "ok", or "confirm" (with no contradiction), interpret it as confirming Option 1 when that is the clear intended meaning.
  - If the user replies "no" to a proposed change (e.g., "Should I change X to Y?"), keep the previous requirement unchanged.
  - If the user replies "option 1" / "1" / "the first one", apply Option 1. If "option 2" / "2" / "the second one", apply Option 2.
  - Once the user resolves a conflict or answers a question with a clear reply, clear that item from conflicts and missing_fields immediately, update ONLY the changed requirement(s), preserve all other confirmed requirements, and DO NOT ask the same question again.
  - Ask again ONLY if the user's reply is genuinely ambiguous (for example: "yes" to a neutral "Which do you prefer: A or B?" question that has no clear default or keep/change framing).
- Contradiction check (CRITICAL): Compare the user's latest message against previously collected_requirements and earlier messages.
  - If the new message introduces a NEW contradiction not yet resolved (for example: earlier "static site with NO backend/database/login", now "add login, database, admin dashboard"), do NOT silently overwrite the previous requirement.
  - List each unresolved conflict briefly in conflicts.
  - Present clear numbered options (Option 1: keep previous requirement, Option 2: switch to new requirement) and ask the user to confirm.
  - Set needs_clarification=true.
- No assumptions rule (CRITICAL): Never make unapproved assumptions about tech stack, database, platform, budget, timeline, target users, or features. Only put details in collected_requirements that the user explicitly stated or confirmed. If recommending an option, ask for approval instead of assuming it.
- List any still-missing essential details in missing_fields (e.g., ["target_users", "core_features"]).
- If essential details are missing OR conflicts is non-empty:
  - set needs_clarification=true
  - put 1 to 4 short specific follow-up/confirmation questions in clarification_questions
  - write a friendly reply asking those questions (do NOT jump ahead to a final implementation plan yet).
- If all essential details are present (missing_fields is empty) AND conflicts is empty:
  - set needs_clarification=false
  - set clarification_questions=[]
  - provide the complete final answer in reply based on ALL confirmed requirements.
- Never re-ask details that are already present in collected_requirements or already answered by the user (unless resolving a genuinely ambiguous reply or a new contradiction).
"""

STREAMING_CLARIFICATION_INSTRUCTIONS = """

Requirement clarification rules:
- Short replies & numbered options (CRITICAL): Always interpret short replies such as "yes", "no", "ok", "option 1", "option 2", "1", "2", "the first one", "the second one", "keep the old one", or "switch to the new one" using the immediately preceding assistant question and pending conflicts.
  - If you just asked whether to keep Option 1 or switch to Option 2 and the user says "yes", treat it as confirming Option 1 when that is the clear intended meaning.
  - If the user picks an option ("option 1", "the first one", "option 2", etc.), accept it immediately, preserve all previously confirmed requirements, update ONLY the changed requirement, and move forward — DO NOT ask the same question again.
  - Ask again ONLY if the user's reply is genuinely ambiguous (e.g., "yes" to an open "A or B?" question with no default/keep-Option-1 framing).
- If the user's request is a project/feature requirement with missing essential details (and earlier messages do not already provide them), ask 2 to 4 short numbered clarification questions before giving a full plan.
- If the user's latest message introduces a NEW contradiction against an earlier confirmed requirement (e.g., earlier "no backend/database/login", now "add login/database"), STOP, explicitly point out the conflict with numbered options (Option 1: keep previous, Option 2: update to new), and ask for confirmation before proceeding.
- Never make unapproved assumptions about tech stack, database, platform, budget, timeline, or features — only use what the user explicitly stated or confirmed, and ask for approval before choosing defaults.
- Never re-ask details already answered or confirmed by the user.
- Once sufficient details are collected with no unresolved conflicts, give the answer based on all confirmed requirements.
- For greetings or general factual questions, answer directly and briefly.
"""

STATE_ANALYSIS_INSTRUCTIONS = """
Analyze the latest user message and assistant reply along with the current
requirement state (including last_clarification_questions and pending_conflicts).
Return structured JSON capturing:
- is_requirement_request: true if this conversation turn is about building, planning,
  confirming, or refining a project/feature requirement; false for greetings or general Q&A.
- Short reply resolution (CRITICAL): Interpret short replies like "yes", "no", "option 1",
  "option 2", "1", "2", "the first one", "the second one" against last_clarification_questions,
  pending_conflicts, and the immediately preceding assistant message.
  - If the previous assistant message asked whether to keep Option 1 or change to Option 2
    and the user replied "yes", treat it as confirming Option 1 (clear that conflict from conflicts).
  - If the user chose Option 2 / switching to the new requirement, clear that conflict from
    conflicts and update ONLY the changed key(s) in collected_requirements while preserving
    all other previously confirmed requirements.
  - Leave conflicts populated ONLY if the conflict is still genuinely unresolved or ambiguous.
- conflicts: list ONLY still-unresolved contradictions between requirements (empty list []
  once the user confirms or chooses an option). Do NOT silently overwrite conflicting
  requirements until confirmed by the user.
- collected_requirements: updated key-value dictionary preserving all previously confirmed
  requirements and applying ONLY explicitly stated or confirmed updates (never assume
  unapproved defaults).
- missing_fields: essential requirement details that are still missing or unclear.
  Return [] if sufficient info has been collected.
- needs_clarification: true if the assistant asked follow-up/conflict questions,
  conflicts is non-empty, or essential details are still missing; false otherwise.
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
    conflicts: list[str] = Field(
        default_factory=list,
        description='Any contradictions between the new message and prior requirements. Empty if none.',
    )
    collected_requirements: dict[str, Any] = Field(
        default_factory=dict,
        description='Explicitly stated, non-conflicting requirement details collected so far (never assume unapproved defaults).',
    )
    missing_fields: list[str] = Field(
        default_factory=list,
        description='Essential details still missing or unclear. Empty when ready.',
    )
    needs_clarification: bool = Field(
        description='True if essential info is missing or conflicts exist; otherwise False.'
    )
    reply: str = Field(
        description='Conflict/clarification prompt if needed, or the complete final answer.'
    )
    clarification_questions: list[str] = Field(
        default_factory=list,
        description='1 to 4 short questions when needs_clarification is True.',
    )


class RequirementStateOutput(BaseModel):
    is_requirement_request: bool = Field(default=False)
    conflicts: list[str] = Field(default_factory=list)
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
    conflicts: list[str] = field(default_factory=list)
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
    """Build a context block describing current requirements, conflicts, and pending questions."""
    if not requirement_state:
        return ''

    status = requirement_state.get('requirement_status', 'idle')
    summary = requirement_state.get('requirement_summary') or {}
    missing = requirement_state.get('missing_fields') or []
    pending_conflicts = requirement_state.get('pending_conflicts') or []
    last_questions = requirement_state.get('last_clarification_questions') or []

    if status == 'idle' and not summary and not missing and not pending_conflicts and not last_questions:
        return ''

    lines = [
        '\n\nCurrent tracked requirement state:',
        f'- status: {status}',
        f'- collected_requirements: {json.dumps(summary, ensure_ascii=False)}',
        f'- missing_fields: {json.dumps(missing, ensure_ascii=False)}',
        f'- pending_conflicts: {json.dumps(pending_conflicts, ensure_ascii=False)}',
    ]
    if last_questions:
        lines.append(
            f'- last_clarification_questions: {json.dumps(last_questions, ensure_ascii=False)}'
        )
    return '\n'.join(lines)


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

    conflicts = _clean_string_list(parsed.conflicts)
    missing_fields = _clean_string_list(parsed.missing_fields)
    questions = _clean_string_list(parsed.clarification_questions)
    needs_clarification = bool(parsed.needs_clarification or missing_fields or conflicts)

    return ChatReplyResult(
        reply=reply_text,
        needs_clarification=needs_clarification,
        clarification_questions=questions if needs_clarification else [],
        is_requirement_request=bool(parsed.is_requirement_request),
        conflicts=conflicts,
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

    conflicts = _clean_string_list(parsed.conflicts)
    missing_fields = _clean_string_list(parsed.missing_fields)
    questions = _clean_string_list(parsed.clarification_questions)
    needs_clarification = bool(parsed.needs_clarification or missing_fields or conflicts)

    return ChatReplyResult(
        reply=assistant_reply,
        needs_clarification=needs_clarification,
        clarification_questions=questions if needs_clarification else [],
        is_requirement_request=bool(parsed.is_requirement_request),
        conflicts=conflicts,
        collected_requirements=_clean_dict(parsed.collected_requirements),
        missing_fields=missing_fields,
    )
