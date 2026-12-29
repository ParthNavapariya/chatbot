import json

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import Count
from django.http import StreamingHttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import generics, permissions, status
from rest_framework.authtoken.models import Token
from rest_framework.authtoken.serializers import AuthTokenSerializer
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Conversation, Message
from .serializers import (
    ChatRequestSerializer,
    ConversationDetailSerializer,
    ConversationSerializer,
    MessageSerializer,
    RegisterSerializer,
    UserSerializer,
)
from .services import (
    AIServiceError,
    analyze_requirement_state,
    generate_chat_result,
    stream_chat_chunks,
)


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

def _get_recent_history(conversation):
    """Return the last N messages of a conversation in oldest-to-newest order."""
    limit = max(int(getattr(settings, 'AI_MAX_HISTORY_MESSAGES', 20)), 0)
    if limit == 0:
        return []

    recent = list(
        conversation.messages.order_by('-created_at', '-id').values('role', 'content')[:limit]
    )
    recent.reverse()
    return recent


def _get_requirement_state(conversation):
    """Collect current requirement state, pending conflicts, and last asked questions."""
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
    Update the conversation's requirement state safely.

    - If there are unresolved conflicts, keep the old summary (no silent overwrite).
    - If conflicts are resolved, merge new changes while keeping confirmed details.
    - Keep status as 'clarifying' until both conflicts and missing_fields are empty.
    """
    conflicts = list(getattr(result, 'conflicts', None) or [])
    missing_fields = list(result.missing_fields or [])

    is_active_requirement = (
        result.is_requirement_request
        or conversation.requirement_status == Conversation.RequirementStatus.CLARIFYING
        or bool(result.needs_clarification)
        or bool(missing_fields)
        or bool(conflicts)
        or bool(conversation.pending_conflicts)
    )

    if not is_active_requirement:
        conversation.save(
            update_fields=[
                'requirement_status',
                'requirement_summary',
                'missing_fields',
                'pending_conflicts',
                'updated_at',
            ]
        )
        return False, [], []

    if conflicts:
        # Keep old confirmed requirements until the user resolves the conflict.
        conversation.pending_conflicts = conflicts
    else:
        merged_summary = dict(conversation.requirement_summary or {})
        merged_summary.update(result.collected_requirements or {})
        conversation.requirement_summary = merged_summary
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

    conversation.save(
        update_fields=[
            'requirement_status',
            'requirement_summary',
            'missing_fields',
            'pending_conflicts',
            'updated_at',
        ]
    )
    return needs_clarification, questions, conflicts


def _get_or_create_conversation(user, user_text, conversation_id=None):
    """Fetch an existing conversation owned by the user, or create a new one."""
    if conversation_id:
        conversation = get_object_or_404(Conversation, id=conversation_id, user=user)
        return conversation, False

    title = user_text[:60] if len(user_text) <= 60 else f'{user_text[:57]}...'
    conversation = Conversation.objects.create(user=user, title=title)
    return conversation, True


def _build_chat_payload(conversation, assistant_message, conflicts, user_message=None):
    """Build the standard JSON payload returned by chat and streaming endpoints."""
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


def _auth_response(user, http_status):
    """Create/fetch an auth token and return the standard auth response."""
    token, _ = Token.objects.get_or_create(user=user)
    return Response(
        {'token': token.key, 'user': UserSerializer(user).data},
        status=http_status,
    )


def _format_sse(payload):
    """Format a Python dict as a Server-Sent Event (SSE) message."""
    return f'data: {json.dumps(payload)}\n\n'


def _process_chat_message(user, user_text, conversation_id=None):
    """Handle a normal (non-streaming) chat message inside a DB transaction."""
    try:
        with transaction.atomic():
            conversation, _ = _get_or_create_conversation(user, user_text, conversation_id)
            history = _get_recent_history(conversation)
            requirement_state = _get_requirement_state(conversation)

            user_message = Message.objects.create(
                conversation=conversation,
                role=Message.Role.USER,
                content=user_text,
            )

            result = generate_chat_result(
                user_message=user_text,
                history=history,
                requirement_state=requirement_state,
            )

            needs_clarification, questions, conflicts = _apply_requirement_state(
                conversation, result
            )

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

    payload = _build_chat_payload(conversation, assistant_message, conflicts, user_message)
    return None, payload


# ---------------------------------------------------------------------------
# Health & authentication views
# ---------------------------------------------------------------------------

class HealthCheckView(APIView):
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
                'status': 'ok' if db_status == 'ok' else 'error',
                'service': 'chatbot-api',
                'database': db_status,
                'ai_provider': settings.AI_PROVIDER,
            },
            status=http_status,
        )


class RegisterView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return _auth_response(user, status.HTTP_201_CREATED)


class LoginView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = AuthTokenSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        return _auth_response(serializer.validated_data['user'], status.HTTP_200_OK)


class MeView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response(UserSerializer(request.user).data, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# Conversation views
# ---------------------------------------------------------------------------

class ConversationListCreateView(generics.ListCreateAPIView):
    """List the logged-in user's conversations or create a new one."""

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
    """Open, rename, or delete one of the logged-in user's conversations."""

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
    """Get messages in chronological order or send a message to a specific chat."""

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


# ---------------------------------------------------------------------------
# Chat message views (normal & SSE streaming)
# ---------------------------------------------------------------------------

class ChatMessageView(APIView):
    """Send a chat message; creates a new conversation if conversation_id is omitted."""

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
    """Stream AI reply chunks over SSE, update requirement state, and save messages."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = ChatRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user_text = serializer.validated_data['message']
        conversation_id = serializer.validated_data.get('conversation_id')

        conversation, created_new = _get_or_create_conversation(
            request.user, user_text, conversation_id
        )
        history = _get_recent_history(conversation)
        requirement_state = _get_requirement_state(conversation)

        user_message = Message.objects.create(
            conversation=conversation,
            role=Message.Role.USER,
            content=user_text,
        )

        def event_stream():
            chunks = []

            yield _format_sse({
                'type': 'start',
                'conversation_id': str(conversation.id),
                'user_message': MessageSerializer(user_message).data,
            })

            try:
                for chunk in stream_chat_chunks(
                    user_message=user_text,
                    history=history,
                    requirement_state=requirement_state,
                ):
                    chunks.append(chunk)
                    yield _format_sse({'type': 'delta', 'text': chunk})
            except AIServiceError as exc:
                # Roll back partial DB rows when streaming fails.
                if created_new:
                    conversation.delete()
                else:
                    user_message.delete()

                yield _format_sse({
                    'type': 'error',
                    'detail': str(exc) or 'AI service failed to stream a reply.',
                })
                return

            full_reply = ''.join(chunks).strip()

            state_result = analyze_requirement_state(
                user_message=user_text,
                assistant_reply=full_reply,
                history=history,
                requirement_state=requirement_state,
            )
            needs_clarification, questions, conflicts = _apply_requirement_state(
                conversation, state_result
            )

            assistant_message = Message.objects.create(
                conversation=conversation,
                role=Message.Role.ASSISTANT,
                content=full_reply,
                needs_clarification=needs_clarification,
                clarification_questions=questions,
            )

            done_payload = _build_chat_payload(conversation, assistant_message, conflicts)
            done_payload['type'] = 'done'
            yield _format_sse(done_payload)

        response = StreamingHttpResponse(event_stream(), content_type='text/event-stream')
        response['Cache-Control'] = 'no-cache'
        response['X-Accel-Buffering'] = 'no'
        return response
