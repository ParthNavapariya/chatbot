"""
AI reply service for the chatbot.

Supported providers (set AI_PROVIDER in .env):
- "gemini": Google Gemini API (official google-genai SDK)
- "echo":   Simple offline reply for testing without an API key
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from django.conf import settings
from google import genai
from pydantic import BaseModel, Field, ValidationError

from .markdown_utils import clean_markdown


# ---------------------------------------------------------------------------
# 1. Prompt instructions (shared rules keep every mode consistent)
# ---------------------------------------------------------------------------

MARKDOWN_INSTRUCTIONS = """

Markdown formatting rules:
- Format responses in clean, standard GitHub-Flavored Markdown (GFM) compatible with react-markdown and remark-gfm.
- Use headings (##, ###), concise paragraphs, bullet lists (- ), numbered lists (1. ), tables (| Col | Col | with | --- | --- | separator), and fenced code blocks with language tags only when helpful.
- Do NOT use raw HTML tags or auto-loaded remote image syntax (![alt](url)).
- Put blank lines before and after headings, lists, tables, and code blocks.
- Keep greetings, general Q&A, and short replies natural and brief. Do NOT force requirement sections onto greetings or simple factual questions.
- When asking clarification questions, format them as a clean numbered list (1. , 2. , ...).
- Do NOT unnecessarily escape Markdown syntax characters (write ##, **, -, |, _ directly without backslashes).
- Do NOT wrap the entire response in a ```markdown code fence.
- Do NOT duplicate headings or repeat identical content across sections.
"""

STRUCTURED_REQUIREMENT_INSTRUCTIONS = """

Structured requirement & Agile user story generation rules:
- When generating a complete project or feature requirement specification (after essential clarification is complete, or when the user explicitly provides full requirements and asks for a structured breakdown), ALWAYS include these 6 sections in this exact order using ## headings:
  1. ## Project Overview
     - Concise summary of the project goal, problem/purpose, and confirmed scope.
  2. ## Target Users
     - Bullet list of the explicitly stated user roles and how each interacts with the product.
  3. ## Epics
     - Bullet list of distinct high-level Epics with IDs (e.g., "- **EP-01: Epic Name** — short goal description.").
  4. ## User Stories
     - Group development-ready Agile user stories under matching Epic subsections using ### headings (e.g., "### EP-01: Epic Name"), ready to copy directly into Jira, Linear, or Azure DevOps.
     - Every Epic listed in ## Epics must have relevant User Stories grouped under it.
     - For EACH user story (e.g., "#### US-01: Short Story Title"), include all 8 fields cleanly in Markdown:
       - **Epic:** EP-XX: Epic Name
       - **User Story:** As a <role>, I want <goal>, so that <benefit>.
       - **Objective:** Clear business outcome / value delivered.
       - **Functional Requirements:** Actionable bullet list of behaviors required for this story.
       - **Acceptance Criteria:** Testable **Given / When / Then** scenarios (happy path + key failure/validation cases).
       - **Dependencies:** Related story IDs or prerequisites (write "None" if independent).
       - **Assumptions:** Explicit assumptions where minor details are unstated (write "None" if none).
       - **Priority:** High, Medium, or Low.
       - **Edge Cases, Exceptions, Negative Scenarios & Validation Requirements:** Concise bullets covering boundary conditions, error/exception handling, unauthorized or invalid actions, and input/business-rule validations.
  5. ## Core Features
     - Concise bullet list or GFM table summarizing confirmed capabilities without duplicating User Stories verbatim.
  6. ## Technical Architecture
     - Bullet list covering ONLY explicitly stated or confirmed technical details (frontend, backend, database, authentication, platform, hosting/deployment, integrations).
     - Mark any unspecified technical detail as "To be confirmed" — NEVER invent an unapproved stack, cloud provider, database, library, budget, timeline, or feature.
- When the user asks specifically for user stories / acceptance criteria (without needing the full 6-section project document), output the Epic-grouped Agile user stories above using all 8 fields plus Edge Cases, Exceptions, Negative Scenarios & Validation Requirements.
- Duplicate & overlap detection: Check generated stories against each other and against any stories already in the conversation history. Include a brief "## Duplicate / Overlap Check" section ONLY when actual duplicate or overlapping stories are detected (flagging the overlapping story IDs and how to resolve/merge them). Do NOT include this section when there are no duplicates or overlaps.
- Stakeholder feedback refinement: When the user gives feedback on an existing story (e.g., "update US-01 to add OTP"), preserve all unrelated stories and confirmed details unchanged, refine ONLY the impacted story (and its dependencies/overlap check if affected), keep all 8 Agile fields intact, and briefly list what changed.
- Do NOT generate the full specification prematurely when essential details (such as core goal/features, target users, or platform) are still missing; ask 2 to 4 concise numbered clarification questions first.
- Do NOT ask unnecessary clarification questions when sufficient details are already provided.
"""

CORE_RULES = """
- Short replies & options: Interpret "yes", "no", "ok", "option 1", "option 2", "1", "2", "the first one", "the second one", "keep the old one", or "switch to the new one" using the previous assistant message, last_clarification_questions, and pending_conflicts.
  - If the previous question asked whether to keep Option 1 or change to Option 2 and the user says "yes", treat it as confirming Option 1 when unambiguous.
  - If the user says "no" to a proposed change, keep the previous requirement unchanged.
  - Once a conflict or question is answered clearly, clear it immediately, update ONLY the changed detail(s), keep all other confirmed requirements, and DO NOT ask it again.
  - Re-ask ONLY when the user's reply is genuinely ambiguous (e.g., "yes" to a neutral "A or B?" question with no default).
- Contradictions: If a new message contradicts an earlier requirement (e.g., earlier "no backend/database/login", now "add login/database"), do NOT silently overwrite it. List it in conflicts (when returning JSON), present Option 1 (keep previous) vs Option 2 (switch to new), and ask for confirmation.
- No assumptions: Never assume unapproved tech stack, database, platform, budget, timeline, target users, or features. Only store details the user explicitly stated or confirmed.
- No duplicates: Never re-ask details already answered or confirmed (unless resolving genuine ambiguity or a new conflict).
"""

CLARIFICATION_INSTRUCTIONS = (
    "\n\nRequirement clarification rules:\n"
    "- Set is_requirement_request=true for project/product/feature requests or refinements; false for greetings or general Q&A.\n"
    "- Put all explicitly stated, non-conflicting details in collected_requirements as clean key-value pairs.\n"
    "- Put still-missing essential details in missing_fields.\n"
    + CORE_RULES
    + "- If missing_fields OR conflicts is non-empty: set needs_clarification=true, ask 1 to 4 short questions in clarification_questions, and put a friendly prompt in reply.\n"
    "- If both missing_fields and conflicts are empty: set needs_clarification=false, clarification_questions=[], and give the complete final answer in reply.\n"
)

STREAMING_CLARIFICATION_INSTRUCTIONS = (
    "\n\nRequirement clarification rules:\n"
    "- If a project/feature request is missing essential details, ask 2 to 4 short numbered clarification questions before giving a full plan.\n"
    + CORE_RULES
    + "- For greetings or general factual questions, answer directly and briefly.\n"
)

STATE_ANALYSIS_INSTRUCTIONS = (
    "Analyze the latest user message, assistant reply, and current requirement state "
    "(including last_clarification_questions and pending_conflicts) and return structured JSON.\n"
    "- is_requirement_request: true for project/feature planning or updates; false for greetings or general Q&A.\n"
    "- conflicts: ONLY still-unresolved contradictions ([] once confirmed or resolved).\n"
    "- collected_requirements: previous confirmed requirements merged with ONLY explicitly stated/confirmed non-conflicting updates.\n"
    "- missing_fields: essential details still missing or unclear ([] when ready).\n"
    "- needs_clarification: true if conflicts, missing_fields, or follow-up questions remain.\n"
    "- clarification_questions: exact concise questions asked when needs_clarification is true ([] otherwise).\n"
    + CORE_RULES
)


# ---------------------------------------------------------------------------
# 2. Errors and response models
# ---------------------------------------------------------------------------

class AIServiceError(Exception):
    """Raised when the AI provider fails, times out, or is not configured."""


class RequirementStateOutput(BaseModel):
    is_requirement_request: bool = Field(default=False)
    conflicts: list[str] = Field(default_factory=list)
    collected_requirements: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    needs_clarification: bool = Field(default=False)
    clarification_questions: list[str] = Field(default_factory=list)


class ClarificationOutput(RequirementStateOutput):
    reply: str = Field(
        description='Clarification/conflict prompt if needed, or the complete final answer.'
    )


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
# 3. Gemini client and small helper functions
# ---------------------------------------------------------------------------

# Reuse one client per API key to avoid reopening connections on every message.
_cached_clients = {}


def _get_gemini_client():
    api_key = settings.GEMINI_API_KEY.strip()
    if not api_key:
        raise AIServiceError(
            'GEMINI_API_KEY is missing in .env (or set AI_PROVIDER=echo for offline testing).'
        )
    if api_key not in _cached_clients:
        _cached_clients[api_key] = genai.Client(api_key=api_key)
    return _cached_clients[api_key]


def _format_state_context(requirement_state=None):
    """Format current requirements, conflicts, and last asked questions for the prompt."""
    if not requirement_state:
        return ''

    status = requirement_state.get('requirement_status', 'idle')
    summary = requirement_state.get('requirement_summary') or {}
    missing = requirement_state.get('missing_fields') or []
    pending_conflicts = requirement_state.get('pending_conflicts') or []
    last_questions = requirement_state.get('last_clarification_questions') or []

    if status == 'idle' and not any([summary, missing, pending_conflicts, last_questions]):
        return ''

    lines = [
        '\n\nCurrent tracked requirement state:',
        f'- status: {status}',
        f'- collected_requirements: {json.dumps(summary, ensure_ascii=False)}',
        f'- missing_fields: {json.dumps(missing, ensure_ascii=False)}',
        f'- pending_conflicts: {json.dumps(pending_conflicts, ensure_ascii=False)}',
    ]
    if last_questions:
        lines.append(f'- last_clarification_questions: {json.dumps(last_questions, ensure_ascii=False)}')
    return '\n'.join(lines)


def _format_history(user_message, history=None):
    """Convert saved DB messages into Gemini Interactions step format."""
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


def _base_request(input_data, max_tokens=None):
    """Shared Gemini request options. store=False keeps replies fast since PostgreSQL saves history."""
    return {
        'model': settings.AI_MODEL or 'gemini-3.5-flash-lite',
        'input': input_data,
        'generation_config': {
            'max_output_tokens': max_tokens or settings.AI_MAX_OUTPUT_TOKENS,
        },
        'store': False,
        'timeout': int(getattr(settings, 'AI_REQUEST_TIMEOUT_SECONDS', 30)),
    }


def _json_format(model_cls):
    return {
        'type': 'text',
        'mime_type': 'application/json',
        'schema': model_cls.model_json_schema(),
    }


def _clean_list(items):
    return [str(item).strip() for item in (items or []) if str(item).strip()]


def _clean_dict(data):
    cleaned = {}
    for key, value in (data or {}).items():
        name = str(key).strip()
        if not name or value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, (list, dict)) and not value:
            continue
        cleaned[name] = value
    return cleaned


def _to_chat_result(parsed, reply_text):
    """Convert a parsed Pydantic output into a clean ChatReplyResult."""
    conflicts = _clean_list(parsed.conflicts)
    missing_fields = _clean_list(parsed.missing_fields)
    questions = _clean_list(parsed.clarification_questions)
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


def _echo_text(user_message, history=None):
    return f'[Template:echo] Received: "{user_message}" (history messages: {len(history or [])})'


# ---------------------------------------------------------------------------
# 4. Internal Gemini calls (normal & streaming)
# ---------------------------------------------------------------------------

def _call_gemini(user_message, history=None, use_clarification=True, requirement_state=None):
    client = _get_gemini_client()
    request = _base_request(_format_history(user_message, history))

    system_prompt = (settings.AI_SYSTEM_PROMPT or '').strip()
    state_context = _format_state_context(requirement_state)

    if use_clarification:
        system_prompt = (
            f'{system_prompt}{MARKDOWN_INSTRUCTIONS}'
            f'{STRUCTURED_REQUIREMENT_INSTRUCTIONS}'
            f'{CLARIFICATION_INSTRUCTIONS}{state_context}'
        ).strip()
        request['response_format'] = _json_format(ClarificationOutput)
    else:
        system_prompt = (
            f'{system_prompt}{MARKDOWN_INSTRUCTIONS}'
            f'{STRUCTURED_REQUIREMENT_INSTRUCTIONS}{state_context}'
        ).strip()

    if system_prompt:
        request['system_instruction'] = system_prompt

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
        return ChatReplyResult(reply=clean_markdown(raw_text))

    try:
        parsed = ClarificationOutput.model_validate_json(raw_text)
    except ValidationError as exc:
        raise AIServiceError(f'Gemini returned invalid JSON: {exc}') from exc

    reply_text = clean_markdown(parsed.reply)
    if not reply_text:
        raise AIServiceError('Gemini returned an empty reply.')

    return _to_chat_result(parsed, reply_text)


def _stream_gemini(user_message, history=None, requirement_state=None, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        return

    client = _get_gemini_client()
    request = _base_request(_format_history(user_message, history))
    request['stream'] = True

    system_prompt = (settings.AI_SYSTEM_PROMPT or '').strip()
    system_prompt = (
        f'{system_prompt}{MARKDOWN_INSTRUCTIONS}{STRUCTURED_REQUIREMENT_INSTRUCTIONS}'
    ).strip()
    if getattr(settings, 'AI_CLARIFICATION_ENABLED', True):
        system_prompt = f'{system_prompt}{STREAMING_CLARIFICATION_INSTRUCTIONS}'.strip()
    system_prompt = f'{system_prompt}{_format_state_context(requirement_state)}'.strip()
    if system_prompt:
        request['system_instruction'] = system_prompt

    stream = None
    try:
        stream = client.interactions.create(**request)
        got_text = False

        for event in stream:
            if cancel_event is not None and cancel_event.is_set():
                return
            if getattr(event, 'event_type', None) != 'step.delta':
                continue
            delta = getattr(event, 'delta', None)
            if getattr(delta, 'type', None) != 'text':
                continue
            text = getattr(delta, 'text', '') or ''
            if text:
                if cancel_event is not None and cancel_event.is_set():
                    return
                got_text = True
                yield text
    except AIServiceError:
        raise
    except Exception as exc:
        if cancel_event is not None and cancel_event.is_set():
            return
        raise AIServiceError(f'Gemini streaming failed: {exc}') from exc
    finally:
        if stream is not None and hasattr(stream, 'close'):
            try:
                stream.close()
            except Exception:
                pass

    if cancel_event is not None and cancel_event.is_set():
        return

    if not got_text:
        raise AIServiceError('Gemini returned an empty stream.')


# ---------------------------------------------------------------------------
# 5. Public functions used by views.py
# ---------------------------------------------------------------------------

def generate_chat_result(user_message, history=None, requirement_state=None):
    """Return a ChatReplyResult (reply + clarification + updated requirement state)."""
    provider = settings.AI_PROVIDER.lower().strip()

    if provider == 'gemini':
        use_clarification = bool(getattr(settings, 'AI_CLARIFICATION_ENABLED', True))
        return _call_gemini(user_message, history, use_clarification, requirement_state)

    if provider == 'echo':
        return ChatReplyResult(reply=_echo_text(user_message, history))

    raise AIServiceError(f'Unsupported AI_PROVIDER "{provider}". Use "gemini" or "echo".')


def generate_reply(user_message, history=None, requirement_state=None):
    """Return only the reply text string."""
    return generate_chat_result(user_message, history, requirement_state).reply


def stream_chat_chunks(user_message, history=None, requirement_state=None, cancel_event=None):
    """Yield reply text chunks one by one for real-time SSE streaming."""
    provider = settings.AI_PROVIDER.lower().strip()

    if provider == 'gemini':
        yield from _stream_gemini(user_message, history, requirement_state, cancel_event=cancel_event)
        return

    if provider == 'echo':
        words = _echo_text(user_message, history).split(' ')
        for index, word in enumerate(words):
            if cancel_event is not None and cancel_event.is_set():
                return
            yield word if index == len(words) - 1 else f'{word} '
        return

    raise AIServiceError(f'Unsupported AI_PROVIDER "{provider}". Use "gemini" or "echo".')


def analyze_requirement_state(user_message, assistant_reply, history=None, requirement_state=None):
    """Extract updated requirement state & clarification metadata after a streamed reply."""
    provider = settings.AI_PROVIDER.lower().strip()
    if provider != 'gemini' or not getattr(settings, 'AI_CLARIFICATION_ENABLED', True):
        return ChatReplyResult(reply=assistant_reply)

    prompt_input = f'Latest user message:\n{user_message}\n\nLatest assistant reply:\n{assistant_reply}'
    request = _base_request(_format_history(prompt_input, history), max_tokens=1024)
    request['system_instruction'] = f'{STATE_ANALYSIS_INSTRUCTIONS}{_format_state_context(requirement_state)}'.strip()
    request['response_format'] = _json_format(RequirementStateOutput)

    try:
        interaction = _get_gemini_client().interactions.create(**request)
        raw_text = (interaction.output_text or '').strip()
        if not raw_text:
            return ChatReplyResult(reply=assistant_reply)
        parsed = RequirementStateOutput.model_validate_json(raw_text)
    except Exception:
        # Never fail a completed stream just because background state extraction failed.
        return ChatReplyResult(reply=assistant_reply)

    return _to_chat_result(parsed, assistant_reply)


# ---------------------------------------------------------------------------
# 6. User story & acceptance criteria generation and refinement
# ---------------------------------------------------------------------------

USER_STORY_GENERATION_INSTRUCTIONS = """
You are a senior Business Analyst and Product Owner.
Convert the provided business requirements into structured, engineering-ready user stories and return strict JSON matching the schema.

Rules:
- Convert every distinct business requirement into clear standard user stories: "As a <role>, I want <goal>, so that <benefit>."
- Assign sequential story_code values (e.g., US-01, US-02, ...). Never reuse any story_code already listed under existing_stories.
- For each story, include:
  - epic: concise Epic name grouping related stories.
  - user_story: standard As a / I want / so that statement.
  - objective: clear business value or outcome.
  - functional_requirements: specific, actionable functional behaviors (at least 1).
  - acceptance_criteria: testable Given-When-Then objects ({scenario, given, when, then}) covering happy path, validation, and key failure/edge behaviors (at least 1).
  - dependencies: story codes or prerequisites this story depends on (e.g., "US-01: User authentication").
  - edge_cases: boundary or unusual scenarios to handle.
  - negative_scenarios: invalid actions, failures, or unauthorized attempts.
  - validation_requirements: input, format, constraint, and permission validation rules.
  - assumptions: any explicit assumptions needed where minor details were unspecified (never hide assumptions).
  - priority: "high", "medium", or "low" based on core business criticality.
  - duplicate_warnings: warnings if this story overlaps with another generated story or an existing story.
- Detect duplicate or overlapping stories within the new batch and against existing_stories, and report them in duplicate_or_overlapping_stories.
- Keep outputs grounded in the supplied requirements; do not invent unrelated features.
"""

USER_STORY_REFINEMENT_INSTRUCTIONS = """
You are a senior Business Analyst and Product Owner.
Refine the existing user story strictly according to the stakeholder feedback and return strict JSON matching the schema.

Rules:
- Keep the exact same story_code.
- Update only what the stakeholder feedback requires while preserving valid existing details.
- Maintain standard user story format: "As a <role>, I want <goal>, so that <benefit>."
- Keep functional_requirements actionable and acceptance_criteria in testable Given-When-Then format ({scenario, given, when, then}).
- Update dependencies, edge_cases, negative_scenarios, validation_requirements, assumptions, and priority where impacted by the feedback.
- Flag potential overlap with sibling_stories in duplicate_warnings.
"""

_STOPWORDS = {
    'a', 'an', 'and', 'are', 'as', 'be', 'by', 'can', 'for', 'i', 'in', 'is',
    'my', 'of', 'on', 'or', 'so', 'that', 'the', 'to', 'user', 'users', 'want',
    'with',
}


class AcceptanceCriterionOutput(BaseModel):
    scenario: str = Field(min_length=1)
    given: str = Field(min_length=1)
    when: str = Field(min_length=1)
    then: str = Field(min_length=1)


class UserStoryOutput(BaseModel):
    story_code: str = Field(min_length=1)
    epic: str = Field(min_length=1)
    user_story: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    functional_requirements: list[str] = Field(min_length=1)
    acceptance_criteria: list[AcceptanceCriterionOutput] = Field(min_length=1)
    dependencies: list[str] = Field(default_factory=list)
    edge_cases: list[str] = Field(default_factory=list)
    negative_scenarios: list[str] = Field(default_factory=list)
    validation_requirements: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    priority: Literal['high', 'medium', 'low'] = 'medium'
    duplicate_warnings: list[str] = Field(default_factory=list)


class DuplicateOverlapOutput(BaseModel):
    story_codes: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=1)


class UserStorySetOutput(BaseModel):
    stories: list[UserStoryOutput] = Field(min_length=1)
    duplicate_or_overlapping_stories: list[DuplicateOverlapOutput] = Field(default_factory=list)


def _next_story_code(used_codes):
    """Return the next unused US-XX story code."""
    numbers = []
    for code in used_codes:
        match = re.search(r'(\d+)$', str(code))
        if match:
            numbers.append(int(match.group(1)))
    next_num = max(numbers, default=0) + 1
    while True:
        candidate = f'US-{next_num:02d}'
        if candidate not in used_codes:
            return candidate
        next_num += 1


def _tokenize_story(story_dict):
    text = f"{story_dict.get('user_story', '')} {story_dict.get('objective', '')}".lower()
    tokens = re.findall(r'[a-z0-9]+', text)
    return {tok for tok in tokens if len(tok) > 1 and tok not in _STOPWORDS}


def _jaccard_similarity(tokens_a, tokens_b):
    if not tokens_a or not tokens_b:
        return 0.0
    union = tokens_a | tokens_b
    return len(tokens_a & tokens_b) / len(union)


def _normalize_story_output(story_output, story_code):
    """Validate and clean a Pydantic UserStoryOutput into a plain JSON-safe dict."""
    epic = story_output.epic.strip()
    user_story = story_output.user_story.strip()
    objective = story_output.objective.strip()
    if not epic or not user_story or not objective:
        raise AIServiceError('AI returned a user story with empty epic, user_story, or objective.')

    functional_requirements = _clean_list(story_output.functional_requirements)
    if not functional_requirements:
        raise AIServiceError(f'AI returned no functional requirements for {story_code}.')

    acceptance_criteria = []
    for criterion in story_output.acceptance_criteria:
        scenario = criterion.scenario.strip()
        given = criterion.given.strip()
        when = criterion.when.strip()
        then = criterion.then.strip()
        if not scenario or not given or not when or not then:
            raise AIServiceError(
                f'AI returned an incomplete Given-When-Then acceptance criterion for {story_code}.'
            )
        acceptance_criteria.append({
            'scenario': scenario,
            'given': given,
            'when': when,
            'then': then,
        })
    if not acceptance_criteria:
        raise AIServiceError(f'AI returned no acceptance criteria for {story_code}.')

    priority = str(story_output.priority).lower().strip()
    if priority not in {'high', 'medium', 'low'}:
        priority = 'medium'

    return {
        'story_code': story_code,
        'epic': epic,
        'user_story': user_story,
        'objective': objective,
        'functional_requirements': functional_requirements,
        'acceptance_criteria': acceptance_criteria,
        'dependencies': _clean_list(story_output.dependencies),
        'edge_cases': _clean_list(story_output.edge_cases),
        'negative_scenarios': _clean_list(story_output.negative_scenarios),
        'validation_requirements': _clean_list(story_output.validation_requirements),
        'assumptions': _clean_list(story_output.assumptions),
        'priority': priority,
        'duplicate_warnings': _clean_list(story_output.duplicate_warnings),
    }


def _append_unique(items, text):
    if text not in items:
        items.append(text)


def _detect_overlapping_stories(stories, existing_stories=None, threshold=0.55):
    """Detect high-similarity duplicate/overlapping stories deterministically."""
    overlaps = []
    seen_pairs = set()
    existing_list = list(existing_stories or [])

    # Check within the newly generated batch.
    for i in range(len(stories)):
        tokens_a = _tokenize_story(stories[i])
        for j in range(i + 1, len(stories)):
            tokens_b = _tokenize_story(stories[j])
            score = _jaccard_similarity(tokens_a, tokens_b)
            if score >= threshold:
                code_a = stories[i]['story_code']
                code_b = stories[j]['story_code']
                pair = tuple(sorted([code_a, code_b]))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                pct = int(round(score * 100))
                reason = f'Potential overlap between {code_a} and {code_b} ({pct}% text similarity).'
                overlaps.append({'story_codes': [code_a, code_b], 'reason': reason})
                _append_unique(stories[i]['duplicate_warnings'], reason)
                _append_unique(stories[j]['duplicate_warnings'], reason)

    # Check against existing stories in the same conversation.
    for story in stories:
        tokens_new = _tokenize_story(story)
        for existing in existing_list:
            if existing.get('story_code') == story['story_code']:
                continue
            score = _jaccard_similarity(tokens_new, _tokenize_story(existing))
            if score >= threshold:
                code_a = story['story_code']
                code_b = existing.get('story_code', 'existing')
                pair = tuple(sorted([code_a, code_b]))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                pct = int(round(score * 100))
                reason = f'Potential overlap between {code_a} and existing {code_b} ({pct}% text similarity).'
                overlaps.append({'story_codes': [code_a, code_b], 'reason': reason})
                _append_unique(story['duplicate_warnings'], reason)

    return overlaps


def _echo_user_stories(requirements_text, existing_stories=None):
    used = {s.get('story_code') for s in (existing_stories or []) if s.get('story_code')}
    code = _next_story_code(used)
    story = {
        'story_code': code,
        'epic': 'Core Functionality',
        'user_story': f'As a user, I want {requirements_text[:120].strip()}, so that my requirement is fulfilled.',
        'objective': 'Provide an offline echo user story for testing.',
        'functional_requirements': ['Handle the submitted business requirement cleanly.'],
        'acceptance_criteria': [
            {
                'scenario': 'Happy path',
                'given': 'the user provides valid input',
                'when': 'the user submits the request',
                'then': 'the system processes and saves the result successfully',
            },
        ],
        'dependencies': [],
        'edge_cases': ['Empty or whitespace-only input is submitted.'],
        'negative_scenarios': ['Unauthorized user attempts to access the action.'],
        'validation_requirements': ['Required fields must be non-empty and properly typed.'],
        'assumptions': ['Echo provider is used for offline testing only.'],
        'priority': 'medium',
        'duplicate_warnings': [],
    }
    overlaps = _detect_overlapping_stories([story], existing_stories)
    return {'stories': [story], 'duplicate_or_overlapping_stories': overlaps}


def generate_user_stories(requirements_text, existing_stories=None, conversation_context=None):
    """Generate validated structured user stories & Given-When-Then acceptance criteria."""
    cleaned_requirements = (requirements_text or '').strip()
    if not cleaned_requirements:
        raise AIServiceError('Business requirements text is required to generate user stories.')

    provider = settings.AI_PROVIDER.lower().strip()
    if provider == 'echo':
        return _echo_user_stories(cleaned_requirements, existing_stories)
    if provider != 'gemini':
        raise AIServiceError(f'Unsupported AI_PROVIDER "{provider}". Use "gemini" or "echo".')

    context_parts = [f'Business requirements:\n{cleaned_requirements}']
    if conversation_context:
        context_parts.append(f'Conversation context:\n{json.dumps(conversation_context, ensure_ascii=False)}')
    if existing_stories:
        compact_existing = [
            {
                'story_code': s.get('story_code'),
                'epic': s.get('epic'),
                'user_story': s.get('user_story'),
                'objective': s.get('objective'),
            }
            for s in existing_stories
        ]
        context_parts.append(f'existing_stories:\n{json.dumps(compact_existing, ensure_ascii=False)}')

    request = _base_request('\n\n'.join(context_parts))
    request['system_instruction'] = USER_STORY_GENERATION_INSTRUCTIONS.strip()
    request['response_format'] = _json_format(UserStorySetOutput)

    try:
        interaction = _get_gemini_client().interactions.create(**request)
    except Exception as exc:
        raise AIServiceError(f'Gemini user story generation failed: {exc}') from exc

    if getattr(interaction, 'status', None) == 'incomplete':
        raise AIServiceError(
            'Gemini response was cut off before finishing user story JSON output. '
            'Increase AI_MAX_OUTPUT_TOKENS in .env or split the requirements.'
        )

    raw_text = (interaction.output_text or '').strip()
    if not raw_text:
        raise AIServiceError('Gemini returned an empty response while generating user stories.')

    try:
        parsed = UserStorySetOutput.model_validate_json(raw_text)
    except ValidationError as exc:
        raise AIServiceError(f'Gemini returned invalid user story JSON: {exc}') from exc

    used_codes = {s.get('story_code') for s in (existing_stories or []) if s.get('story_code')}
    normalized_stories = []
    for item in parsed.stories:
        requested_code = item.story_code.strip().upper()
        if not requested_code or requested_code in used_codes:
            requested_code = _next_story_code(used_codes)
        used_codes.add(requested_code)
        normalized_stories.append(_normalize_story_output(item, requested_code))

    overlaps = [
        {'story_codes': _clean_list(entry.story_codes), 'reason': entry.reason.strip()}
        for entry in parsed.duplicate_or_overlapping_stories
        if entry.reason.strip()
    ]
    detected = _detect_overlapping_stories(normalized_stories, existing_stories)
    existing_reasons = {o['reason'] for o in overlaps}
    for entry in detected:
        if entry['reason'] not in existing_reasons:
            overlaps.append(entry)

    return {
        'stories': normalized_stories,
        'duplicate_or_overlapping_stories': overlaps,
    }


def refine_user_story(story_data, feedback, other_stories=None):
    """Refine an existing user story based on stakeholder feedback and validate JSON output."""
    cleaned_feedback = (feedback or '').strip()
    if not cleaned_feedback:
        raise AIServiceError('Stakeholder feedback is required to refine a user story.')

    story_code = story_data['story_code']
    provider = settings.AI_PROVIDER.lower().strip()
    if provider == 'echo':
        refined = dict(story_data)
        refined['objective'] = f"{story_data['objective']} (Refined: {cleaned_feedback})"
        refined['assumptions'] = list(story_data.get('assumptions') or []) + [
            f'Echo refinement applied for feedback: {cleaned_feedback}'
        ]
        refined['duplicate_warnings'] = list(story_data.get('duplicate_warnings') or [])
        _detect_overlapping_stories([refined], other_stories)
        return refined

    if provider != 'gemini':
        raise AIServiceError(f'Unsupported AI_PROVIDER "{provider}". Use "gemini" or "echo".')

    prompt_parts = [
        f'existing_story:\n{json.dumps(story_data, ensure_ascii=False)}',
        f'stakeholder_feedback:\n{cleaned_feedback}',
    ]
    if other_stories:
        compact_siblings = [
            {
                'story_code': s.get('story_code'),
                'epic': s.get('epic'),
                'user_story': s.get('user_story'),
                'objective': s.get('objective'),
            }
            for s in other_stories
        ]
        prompt_parts.append(f'sibling_stories:\n{json.dumps(compact_siblings, ensure_ascii=False)}')

    request = _base_request('\n\n'.join(prompt_parts))
    request['system_instruction'] = USER_STORY_REFINEMENT_INSTRUCTIONS.strip()
    request['response_format'] = _json_format(UserStoryOutput)

    try:
        interaction = _get_gemini_client().interactions.create(**request)
    except Exception as exc:
        raise AIServiceError(f'Gemini user story refinement failed: {exc}') from exc

    if getattr(interaction, 'status', None) == 'incomplete':
        raise AIServiceError(
            'Gemini response was cut off before finishing refined story JSON output.'
        )

    raw_text = (interaction.output_text or '').strip()
    if not raw_text:
        raise AIServiceError('Gemini returned an empty response while refining the user story.')

    try:
        parsed = UserStoryOutput.model_validate_json(raw_text)
    except ValidationError as exc:
        raise AIServiceError(f'Gemini returned invalid refined story JSON: {exc}') from exc

    refined = _normalize_story_output(parsed, story_code)
    _detect_overlapping_stories([refined], other_stories)
    return refined
