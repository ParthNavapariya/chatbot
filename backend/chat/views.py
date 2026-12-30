import json
import logging
import threading
import uuid

from django.conf import settings
from django.db import DatabaseError, close_old_connections, connection, transaction
from django.db.models import Count
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, permissions, status
from rest_framework.authtoken.models import Token
from rest_framework.authtoken.serializers import AuthTokenSerializer
from rest_framework.response import Response
from rest_framework.views import APIView

from .markdown_utils import clean_markdown
from .models import Conversation, Message, RequirementVersion, UserStory
from .serializers import (
    ChatRequestSerializer,
    ConversationDetailSerializer,
    ConversationSerializer,
    MessageContentUpdateSerializer,
    MessageSerializer,
    RegisterSerializer,
    RequirementVersionCreateSerializer,
    RequirementVersionSerializer,
    UserSerializer,
    UserStoryGenerateSerializer,
    UserStoryRefineSerializer,
    UserStorySerializer,
)
from .services import (
    AIServiceError,
    analyze_requirement_state,
    generate_chat_result,
    generate_user_stories,
    refine_user_story,
    stream_chat_chunks,
)
from .versioning import (
    build_structured_snapshot,
    compare_requirement_versions,
    create_requirement_version,
)

logger = logging.getLogger(__name__)

# Fields updated whenever requirement clarification state changes.
STATE_FIELDS = [
    'requirement_status',
    'requirement_summary',
    'missing_fields',
    'pending_conflicts',
    'updated_at',
]

# Simple greetings on an idle chat do not need an extra AI analysis call.
TRIVIAL_GREETINGS = {'hi', 'hello', 'hey', 'hii', 'thanks', 'thank you', 'bye', 'ok', 'okay'}

# Tracks active streaming requests per user so Stop cancels only the owner's stream.
_active_streams = {}
_active_streams_lock = threading.Lock()


def _register_stream(user_id):
    stream_id = str(uuid.uuid4())
    cancel_event = threading.Event()
    with _active_streams_lock:
        _active_streams[stream_id] = {'user_id': user_id, 'event': cancel_event}
    return stream_id, cancel_event


def _cancel_stream(stream_id, user_id):
    with _active_streams_lock:
        entry = _active_streams.get(stream_id)
        if not entry or entry['user_id'] != user_id:
            return False
        entry['event'].set()
        return True


def _unregister_stream(stream_id):
    with _active_streams_lock:
        _active_streams.pop(stream_id, None)


def _rollback_stream_rows(conversation, user_message, created_new):
    """Safely delete uncommitted turn rows when streaming fails or is cancelled."""
    try:
        if created_new:
            conversation.delete()
        else:
            user_message.delete()
    except Exception:
        logger.exception('Failed to roll back partial chat rows for conversation %s', conversation.id)


# ---------------------------------------------------------------------------
# 1. Conversation & requirement helpers
# ---------------------------------------------------------------------------

def _get_or_create_conversation(user, user_text, conversation_id=None):
    """Fetch an existing chat owned by the user, or create a new one."""
    if conversation_id:
        conversation = get_object_or_404(Conversation, id=conversation_id, user=user)
        return conversation, False

    title = user_text[:60] if len(user_text) <= 60 else f'{user_text[:57]}...'
    conversation = Conversation.objects.create(user=user, title=title)
    return conversation, True


def _get_recent_history(conversation):
    """Return the last N messages in oldest-to-newest order."""
    limit = max(int(getattr(settings, 'AI_MAX_HISTORY_MESSAGES', 20)), 0)
    if limit == 0:
        return []

    recent = list(
        conversation.messages
        .order_by('-created_at', '-id')
        .values('role', 'content')[:limit]
    )
    recent.reverse()
    return recent


def _get_requirement_state(conversation):
    """Build the requirement state dict passed to the AI on every turn."""
    last_assistant = (
        conversation.messages
        .filter(role=Message.Role.ASSISTANT)
        .order_by('-created_at', '-id')
        .only('needs_clarification', 'clarification_questions')
        .first()
    )

    last_questions = []
    if last_assistant and last_assistant.needs_clarification:
        last_questions = list(last_assistant.clarification_questions or [])

    return {
        'requirement_status': conversation.requirement_status,
        'requirement_summary': conversation.requirement_summary or {},
        'missing_fields': conversation.missing_fields or [],
        'pending_conflicts': conversation.pending_conflicts or [],
        'last_clarification_questions': last_questions,
    }


def _apply_requirement_state(conversation, result):
    """
    Save the updated requirement state safely on the conversation.

    - Unresolved conflict: keep the old summary (do not overwrite silently).
    - Conflict resolved: merge new values while keeping confirmed details.
    - Stay in 'clarifying' until both conflicts and missing_fields are empty.
    """
    conflicts = list(getattr(result, 'conflicts', None) or [])
    missing_fields = list(result.missing_fields or [])

    is_active = (
        result.is_requirement_request
        or conversation.requirement_status == Conversation.RequirementStatus.CLARIFYING
        or bool(result.needs_clarification)
        or bool(missing_fields)
        or bool(conflicts)
        or bool(conversation.pending_conflicts)
    )

    if not is_active:
        conversation.save(update_fields=STATE_FIELDS)
        return False, [], []

    if conflicts:
        # Keep old confirmed requirements until the user resolves the conflict.
        conversation.pending_conflicts = conflicts
    else:
        updated_summary = dict(conversation.requirement_summary or {})
        updated_summary.update(result.collected_requirements or {})
        conversation.requirement_summary = updated_summary
        conversation.pending_conflicts = []

    if conflicts or missing_fields or result.needs_clarification:
        conversation.requirement_status = Conversation.RequirementStatus.CLARIFYING
        conversation.missing_fields = missing_fields
        needs_clarification = True
        questions = list(result.clarification_questions or [])
    else:
        conversation.requirement_status = Conversation.RequirementStatus.READY
        conversation.missing_fields = []
        conversation.pending_conflicts = []
        needs_clarification = False
        questions = []

    conversation.save(update_fields=STATE_FIELDS)
    return needs_clarification, questions, conflicts


# ---------------------------------------------------------------------------
# 2. Response & streaming helpers
# ---------------------------------------------------------------------------

def _auth_response(user, http_status):
    """Create or fetch an auth token and return the standard auth response."""
    token, _ = Token.objects.get_or_create(user=user)
    return Response(
        {'token': token.key, 'user': UserSerializer(user).data},
        status=http_status,
    )


def _build_chat_payload(conversation, assistant_message, conflicts, user_message=None):
    """Build the standard JSON payload for normal and streaming chat responses."""
    payload = {
        'conversation_id': str(conversation.id),
        'requirement_status': conversation.requirement_status,
        'requirement_summary': conversation.requirement_summary,
        'missing_fields': conversation.missing_fields,
        'conflicts': conflicts,
        'needs_clarification': assistant_message.needs_clarification,
        'clarification_questions': assistant_message.clarification_questions,
        'reply': MessageSerializer(assistant_message).data,
    }
    if user_message is not None:
        payload['user_message'] = MessageSerializer(user_message).data
    return payload


def _format_sse(payload):
    """Format a dict as a single Server-Sent Event (SSE) line."""
    return f'data: {json.dumps(payload)}\n\n'


def _should_analyze_in_background(user_text, requirement_state):
    """Return True if we should extract requirement state after streaming finishes."""
    if not getattr(settings, 'AI_CLARIFICATION_ENABLED', True):
        return False
    if settings.AI_PROVIDER.lower().strip() != 'gemini':
        return False

    is_idle = requirement_state.get('requirement_status', 'idle') == 'idle'
    has_conflicts = bool(requirement_state.get('pending_conflicts'))
    cleaned = user_text.strip().lower().rstrip('!.?')

    return not (is_idle and not has_conflicts and cleaned in TRIVIAL_GREETINGS)


def _run_background_state_update(
    conversation_id,
    assistant_message_id,
    user_text,
    full_reply,
    history,
    requirement_state,
):
    """Update requirement state & clarification metadata without slowing down the stream."""
    def worker():
        close_old_connections()
        try:
            result = analyze_requirement_state(
                user_message=user_text,
                assistant_reply=full_reply,
                history=history,
                requirement_state=requirement_state,
            )
            conversation = Conversation.objects.get(id=conversation_id)
            needs_clarification, questions, _ = _apply_requirement_state(conversation, result)
            Message.objects.filter(id=assistant_message_id).update(
                needs_clarification=needs_clarification,
                clarification_questions=questions,
            )
        except Exception:
            logger.exception(
                'Background requirement state update failed for conversation %s',
                conversation_id,
            )
        finally:
            close_old_connections()

    threading.Thread(target=worker, daemon=True).start()


def _process_chat_message(user, user_text, conversation_id=None):
    """Process a normal (non-streaming) chat message inside a single DB transaction."""
    try:
        with transaction.atomic():
            # 1. Load chat, recent history, and current requirement state.
            conversation, _ = _get_or_create_conversation(user, user_text, conversation_id)
            history = _get_recent_history(conversation)
            requirement_state = _get_requirement_state(conversation)

            # 2. Save the user's message.
            user_message = Message.objects.create(
                conversation=conversation,
                role=Message.Role.USER,
                content=user_text,
            )

            # 3. Call the AI and update requirement state safely.
            result = generate_chat_result(
                user_message=user_text,
                history=history,
                requirement_state=requirement_state,
            )
            needs_clarification, questions, conflicts = _apply_requirement_state(
                conversation, result
            )

            # 4. Save the assistant's reply.
            assistant_message = Message.objects.create(
                conversation=conversation,
                role=Message.Role.ASSISTANT,
                content=result.reply,
                needs_clarification=needs_clarification,
                clarification_questions=questions,
            )
    except AIServiceError as exc:
        error_response = Response(
            {'detail': str(exc) or 'AI service failed to generate a reply.'},
            status=status.HTTP_502_BAD_GATEWAY,
        )
        return error_response, None

    return None, _build_chat_payload(conversation, assistant_message, conflicts, user_message)


# ---------------------------------------------------------------------------
# 3. Health & auth views
# ---------------------------------------------------------------------------

class HealthCheckView(APIView):
    """Check if the API server and PostgreSQL database are healthy."""

    permission_classes = [permissions.AllowAny]

    def get(self, request):
        db_status = 'ok'
        http_status = status.HTTP_200_OK

        try:
            with connection.cursor() as cursor:
                cursor.execute('SELECT 1')
                cursor.fetchone()
        except DatabaseError:
            db_status = 'error'
            http_status = status.HTTP_503_SERVICE_UNAVAILABLE

        return Response(
            {
                'status': db_status,
                'service': 'chatbot-api',
                'database': db_status,
                'ai_provider': settings.AI_PROVIDER,
            },
            status=http_status,
        )


class RegisterView(APIView):
    """Create a new user account and return an auth token."""

    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return _auth_response(serializer.save(), status.HTTP_201_CREATED)


class LoginView(APIView):
    """Log in with username & password and return an auth token."""

    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = AuthTokenSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        return _auth_response(serializer.validated_data['user'], status.HTTP_200_OK)


class MeView(APIView):
    """Return details of the currently logged-in user."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response(UserSerializer(request.user).data, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# 4. Conversation views
# ---------------------------------------------------------------------------

class ConversationListCreateView(generics.ListCreateAPIView):
    """List the logged-in user's chats or create a new chat."""

    serializer_class = ConversationSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return (
            Conversation.objects
            .filter(user=self.request.user)
            .annotate(message_count=Count('messages'))
            .order_by('-updated_at', '-created_at')
        )

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class ConversationDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Open, rename, or delete a specific chat belonging to the user."""

    serializer_class = ConversationDetailSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return (
            Conversation.objects
            .filter(user=self.request.user)
            .annotate(message_count=Count('messages'))
            .prefetch_related('messages')
        )


class ConversationMessagesView(generics.ListAPIView):
    """List messages in oldest-to-newest order or send a message to this chat."""

    serializer_class = MessageSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        conversation = get_object_or_404(
            Conversation,
            id=self.kwargs['pk'],
            user=self.request.user,
        )
        return conversation.messages.order_by('created_at', 'id')

    def post(self, request, pk):
        serializer = ChatRequestSerializer(data={'message': request.data.get('message')})
        serializer.is_valid(raise_exception=True)

        error_response, payload = _process_chat_message(
            user=request.user,
            user_text=serializer.validated_data['message'],
            conversation_id=pk,
        )
        if error_response is not None:
            return error_response
        return Response(payload, status=status.HTTP_201_CREATED)


class MessageDetailUpdateView(generics.RetrieveUpdateAPIView):
    """Retrieve or edit an AI-generated requirement message owned by the user."""

    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Message.objects.select_related('conversation').filter(
            conversation_id=self.kwargs['conversation_id'],
            conversation__user=self.request.user,
        )

    def get_serializer_class(self):
        if self.request.method in ('PUT', 'PATCH'):
            return MessageContentUpdateSerializer
        return MessageSerializer

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.role != Message.Role.ASSISTANT:
            return Response(
                {'detail': 'Only AI-generated assistant messages can be edited.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = self.get_serializer(instance, data=request.data, partial=False)
        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            locked_conversation = Conversation.objects.select_for_update().get(
                pk=instance.conversation_id
            )
            previous_content = instance.content
            if not RequirementVersion.objects.filter(conversation=locked_conversation).exists():
                create_requirement_version(
                    conversation=locked_conversation,
                    user=request.user,
                    content=previous_content,
                    structured_content=build_structured_snapshot(locked_conversation),
                    source=RequirementVersion.Source.GENERATION,
                    change_note='Initial baseline before edit',
                )

            message = serializer.save()
            locked_conversation.save(update_fields=['updated_at'])

            create_requirement_version(
                conversation=locked_conversation,
                user=request.user,
                content=message.content,
                structured_content=build_structured_snapshot(locked_conversation),
                source=RequirementVersion.Source.EDIT,
                change_note='Edited AI-generated requirement content',
            )

        return Response(MessageSerializer(message).data, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# 5. Chat message views (normal & SSE streaming)
# ---------------------------------------------------------------------------

class ChatMessageView(APIView):
    """Send a message; creates a new conversation if conversation_id is not provided."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = ChatRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        error_response, payload = _process_chat_message(
            user=request.user,
            user_text=serializer.validated_data['message'],
            conversation_id=serializer.validated_data.get('conversation_id'),
        )
        if error_response is not None:
            return error_response
        return Response(payload, status=status.HTTP_201_CREATED)


class ChatMessageStreamView(APIView):
    """Stream AI reply chunks over SSE immediately and update state in the background."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = ChatRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user_text = serializer.validated_data['message']
        conversation_id = serializer.validated_data.get('conversation_id')

        # 1. Load chat, recent history, and current requirement state.
        conversation, created_new = _get_or_create_conversation(
            request.user, user_text, conversation_id
        )
        history = _get_recent_history(conversation)
        requirement_state = _get_requirement_state(conversation)

        # 2. Save the user's message right away.
        user_message = Message.objects.create(
            conversation=conversation,
            role=Message.Role.USER,
            content=user_text,
        )

        # 3. Register a per-user stream cancellation token and stream chunks in real time.
        stream_id, cancel_event = _register_stream(request.user.id)

        def event_stream():
            chunks = []
            completed = False

            try:
                yield _format_sse({
                    'type': 'start',
                    'stream_id': stream_id,
                    'conversation_id': str(conversation.id),
                    'user_message': MessageSerializer(user_message).data,
                })

                if cancel_event.is_set():
                    _rollback_stream_rows(conversation, user_message, created_new)
                    return

                try:
                    for chunk in stream_chat_chunks(
                        user_message=user_text,
                        history=history,
                        requirement_state=requirement_state,
                        cancel_event=cancel_event,
                    ):
                        if cancel_event.is_set():
                            break
                        chunks.append(chunk)
                        yield _format_sse({'type': 'delta', 'text': chunk})
                except AIServiceError as exc:
                    if not cancel_event.is_set():
                        _rollback_stream_rows(conversation, user_message, created_new)
                        yield _format_sse({
                            'type': 'error',
                            'detail': str(exc) or 'AI service failed to stream a reply.',
                        })
                        return

                if cancel_event.is_set():
                    _rollback_stream_rows(conversation, user_message, created_new)
                    return

                # 4. Clean Markdown, save the full reply, and notify the client immediately.
                full_reply = clean_markdown(''.join(chunks))
                if cancel_event.is_set():
                    _rollback_stream_rows(conversation, user_message, created_new)
                    return

                # Guard against the user deleting this conversation while streaming.
                if not Conversation.objects.filter(id=conversation.id).exists():
                    return

                assistant_message = Message.objects.create(
                    conversation=conversation,
                    role=Message.Role.ASSISTANT,
                    content=full_reply,
                )
                conversation.save(update_fields=['updated_at'])
                completed = True

                done_payload = _build_chat_payload(
                    conversation,
                    assistant_message,
                    conversation.pending_conflicts or [],
                )
                done_payload['type'] = 'done'
                yield _format_sse(done_payload)

                # 5. Extract updated requirement state in the background (non-blocking).
                if _should_analyze_in_background(user_text, requirement_state):
                    _run_background_state_update(
                        conversation_id=conversation.id,
                        assistant_message_id=assistant_message.id,
                        user_text=user_text,
                        full_reply=full_reply,
                        history=history,
                        requirement_state=requirement_state,
                    )
            except GeneratorExit:
                # Client disconnected / aborted the fetch before completion.
                cancel_event.set()
                if not completed:
                    _rollback_stream_rows(conversation, user_message, created_new)
                raise
            finally:
                _unregister_stream(stream_id)

        response = StreamingHttpResponse(event_stream(), content_type='text/event-stream')
        response['Cache-Control'] = 'no-cache'
        response['X-Accel-Buffering'] = 'no'
        return response


class ChatMessageStreamCancelView(APIView):
    """Cancel an active AI streaming generation belonging to the authenticated user."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        raw_stream_id = request.data.get('stream_id') if isinstance(request.data, dict) else None
        if not isinstance(raw_stream_id, str) or not raw_stream_id.strip():
            return Response(
                {'detail': 'A valid stream_id string is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            normalized_id = str(uuid.UUID(raw_stream_id.strip()))
        except ValueError:
            return Response(
                {'detail': 'stream_id must be a valid UUID.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cancelled = _cancel_stream(normalized_id, request.user.id)
        return Response(
            {'stream_id': normalized_id, 'cancelled': cancelled},
            status=status.HTTP_200_OK,
        )


# ---------------------------------------------------------------------------
# 6. User story & acceptance criteria views
# ---------------------------------------------------------------------------

def _story_snapshot(story):
    """Build a JSON-safe snapshot of a UserStory for AI context and history."""
    return {
        'story_code': story.story_code,
        'epic': story.epic,
        'user_story': story.user_story,
        'objective': story.objective,
        'functional_requirements': list(story.functional_requirements or []),
        'acceptance_criteria': list(story.acceptance_criteria or []),
        'dependencies': list(story.dependencies or []),
        'edge_cases': list(story.edge_cases or []),
        'negative_scenarios': list(story.negative_scenarios or []),
        'validation_requirements': list(story.validation_requirements or []),
        'assumptions': list(story.assumptions or []),
        'priority': story.priority,
        'duplicate_warnings': list(story.duplicate_warnings or []),
    }


def _collect_conversation_requirements(conversation):
    """Fall back to saved requirement summary or latest assistant reply when body is blank."""
    parts = []
    if conversation.requirement_summary:
        parts.append(json.dumps(conversation.requirement_summary, ensure_ascii=False))

    last_assistant = (
        conversation.messages
        .filter(role=Message.Role.ASSISTANT)
        .order_by('-created_at', '-id')
        .values_list('content', flat=True)
        .first()
    )
    if last_assistant and last_assistant.strip():
        parts.append(last_assistant.strip())

    return '\n\n'.join(parts).strip()


class UserStoryListGenerateView(APIView):
    """List saved user stories or generate new structured user stories for a conversation."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, conversation_id):
        conversation = get_object_or_404(Conversation, id=conversation_id, user=request.user)
        stories = conversation.user_stories.all()
        return Response(
            {
                'conversation_id': str(conversation.id),
                'stories': UserStorySerializer(stories, many=True).data,
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request, conversation_id):
        conversation = get_object_or_404(Conversation, id=conversation_id, user=request.user)
        serializer = UserStoryGenerateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        requirements_text = (serializer.validated_data.get('requirements') or '').strip()
        if not requirements_text:
            requirements_text = _collect_conversation_requirements(conversation)

        if not requirements_text:
            return Response(
                {'detail': 'No business requirements provided or found in this conversation.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        existing_stories = list(conversation.user_stories.all())
        existing_snapshots = [_story_snapshot(story) for story in existing_stories]
        conversation_context = conversation.requirement_summary or None

        try:
            generated = generate_user_stories(
                requirements_text=requirements_text,
                existing_stories=existing_snapshots,
                conversation_context=conversation_context,
            )
        except AIServiceError as exc:
            return Response(
                {'detail': str(exc) or 'AI service failed to generate user stories.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        with transaction.atomic():
            locked_conversation = Conversation.objects.select_for_update().get(pk=conversation.pk)
            created_stories = [
                UserStory.objects.create(conversation=locked_conversation, **story_data)
                for story_data in generated['stories']
            ]
            locked_conversation.save(update_fields=['updated_at'])

            create_requirement_version(
                conversation=locked_conversation,
                user=request.user,
                source=RequirementVersion.Source.GENERATION,
                change_note=f'Generated {len(created_stories)} user stories',
            )

        return Response(
            {
                'conversation_id': str(conversation.id),
                'stories': UserStorySerializer(created_stories, many=True).data,
                'duplicate_or_overlapping_stories': generated['duplicate_or_overlapping_stories'],
            },
            status=status.HTTP_201_CREATED,
        )


class UserStoryDetailView(generics.RetrieveAPIView):
    """Retrieve a single saved user story with its full refinement history."""

    serializer_class = UserStorySerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return UserStory.objects.select_related('conversation').filter(
            conversation_id=self.kwargs['conversation_id'],
            conversation__user=self.request.user,
        )


class UserStoryRefineView(APIView):
    """Refine an existing user story based on stakeholder feedback and save version history."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, conversation_id, pk):
        story = get_object_or_404(
            UserStory.objects.select_related('conversation'),
            id=pk,
            conversation_id=conversation_id,
            conversation__user=request.user,
        )
        serializer = UserStoryRefineSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        feedback = serializer.validated_data['feedback']
        current_snapshot = _story_snapshot(story)
        sibling_stories = [
            _story_snapshot(other)
            for other in story.conversation.user_stories.exclude(id=story.id)
        ]

        try:
            refined = refine_user_story(
                story_data=current_snapshot,
                feedback=feedback,
                other_stories=sibling_stories,
            )
        except AIServiceError as exc:
            return Response(
                {'detail': str(exc) or 'AI service failed to refine the user story.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        with transaction.atomic():
            locked_conversation = Conversation.objects.select_for_update().get(
                pk=story.conversation_id
            )
            if not RequirementVersion.objects.filter(conversation=locked_conversation).exists():
                create_requirement_version(
                    conversation=locked_conversation,
                    user=request.user,
                    structured_content=build_structured_snapshot(locked_conversation),
                    source=RequirementVersion.Source.GENERATION,
                    change_note=f'Baseline before refining {story.story_code}',
                )

            history = list(story.refinement_history or [])
            history.append({
                'version': story.version,
                'feedback': feedback,
                'refined_at': timezone.now().isoformat(),
                'previous_story': current_snapshot,
            })

            story.epic = refined['epic']
            story.user_story = refined['user_story']
            story.objective = refined['objective']
            story.functional_requirements = refined['functional_requirements']
            story.acceptance_criteria = refined['acceptance_criteria']
            story.dependencies = refined['dependencies']
            story.edge_cases = refined['edge_cases']
            story.negative_scenarios = refined['negative_scenarios']
            story.validation_requirements = refined['validation_requirements']
            story.assumptions = refined['assumptions']
            story.priority = refined['priority']
            story.duplicate_warnings = refined['duplicate_warnings']
            story.version += 1
            story.refinement_history = history
            story.save()
            locked_conversation.save(update_fields=['updated_at'])

            create_requirement_version(
                conversation=locked_conversation,
                user=request.user,
                structured_content=build_structured_snapshot(locked_conversation),
                source=RequirementVersion.Source.REFINEMENT,
                change_note=f'Refined {story.story_code}: {feedback[:120]}',
            )

        return Response(UserStorySerializer(story).data, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# 7. Requirement version management & audit views
# ---------------------------------------------------------------------------

def _resolve_version(conversation, raw_ref):
    """Resolve a version by UUID or positive integer version_number within one project."""
    cleaned = (raw_ref or '').strip()
    if not cleaned:
        return None, Response(
            {'detail': 'Both "from" and "to" version identifiers are required.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if cleaned.isdigit():
        version_number = int(cleaned)
        if version_number < 1:
            return None, Response(
                {'detail': f'Invalid version number "{cleaned}".'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        version = RequirementVersion.objects.filter(
            conversation=conversation,
            version_number=version_number,
        ).first()
        if version is None:
            return None, Response(
                {'detail': f'Version v{version_number} not found in this project.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return version, None

    try:
        version_uuid = uuid.UUID(cleaned)
    except ValueError:
        return None, Response(
            {'detail': f'Invalid version identifier "{cleaned}".'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    version = RequirementVersion.objects.filter(
        conversation=conversation,
        id=version_uuid,
    ).first()
    if version is None:
        return None, Response(
            {'detail': f'Version "{cleaned}" not found in this project.'},
            status=status.HTTP_404_NOT_FOUND,
        )
    return version, None


class RequirementVersionListCreateView(APIView):
    """List immutable requirement versions or create a new version snapshot."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, conversation_id):
        conversation = get_object_or_404(Conversation, id=conversation_id, user=request.user)
        versions = conversation.requirement_versions.all()
        return Response(
            {
                'project_id': str(conversation.id),
                'count': versions.count(),
                'versions': RequirementVersionSerializer(versions, many=True).data,
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request, conversation_id):
        conversation = get_object_or_404(Conversation, id=conversation_id, user=request.user)
        serializer = RequirementVersionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data
        try:
            version = create_requirement_version(
                conversation=conversation,
                user=request.user,
                content=data.get('content'),
                structured_content=data.get('structured_content'),
                source=RequirementVersion.Source.MANUAL,
                change_note=data.get('change_note', ''),
            )
        except RuntimeError as exc:
            return Response(
                {'detail': str(exc)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(
            RequirementVersionSerializer(version).data,
            status=status.HTTP_201_CREATED,
        )


class RequirementVersionDetailView(generics.RetrieveAPIView):
    """Retrieve a single immutable requirement version (PUT/PATCH/DELETE disallowed)."""

    serializer_class = RequirementVersionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return RequirementVersion.objects.filter(
            conversation_id=self.kwargs['conversation_id'],
            conversation__user=self.request.user,
        )


class RequirementVersionCompareView(APIView):
    """Compare two immutable requirement versions and return a structured audit report."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, conversation_id):
        conversation = get_object_or_404(Conversation, id=conversation_id, user=request.user)
        from_ref = request.query_params.get('from', '')
        to_ref = request.query_params.get('to', '')

        old_version, err = _resolve_version(conversation, from_ref)
        if err is not None:
            return err

        new_version, err = _resolve_version(conversation, to_ref)
        if err is not None:
            return err

        report = compare_requirement_versions(old_version, new_version)
        return Response(report, status=status.HTTP_200_OK)
