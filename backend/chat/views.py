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


def _get_recent_history(conversation: Conversation) -> list[dict[str, str]]:
    """Return the most recent conversation messages in chronological order."""
    limit = max(int(getattr(settings, 'AI_MAX_HISTORY_MESSAGES', 20)), 0)
    if limit == 0:
        return []
    recent_desc = list(
        conversation.messages.order_by('-created_at', '-id').values('role', 'content')[:limit]
    )
    recent_desc.reverse()
    return recent_desc


def _get_requirement_state(conversation: Conversation) -> dict:
    """Return current requirement state, pending conflicts, and last asked questions."""
    last_assistant = (
        conversation.messages
        .filter(role=Message.Role.ASSISTANT)
        .order_by('-created_at', '-id')
        .only('needs_clarification', 'clarification_questions')
        .first()
    )
    last_questions = (
        list(last_assistant.clarification_questions or [])
        if last_assistant and last_assistant.needs_clarification
        else []
    )
    return {
        'requirement_status': conversation.requirement_status,
        'requirement_summary': conversation.requirement_summary or {},
        'missing_fields': conversation.missing_fields or [],
        'pending_conflicts': conversation.pending_conflicts or [],
        'last_clarification_questions': last_questions,
    }


def _apply_requirement_state(conversation: Conversation, result) -> tuple[bool, list[str], list[str]]:
    """
    Deterministic backend readiness gate.

    - Preserves previous requirement_summary when unresolved conflicts exist (no silent overwrite).
    - When conflicts are resolved, merges updates onto previously confirmed requirement_summary
      so unchanged requirements stay intact and only changed keys update.
    - Persists pending_conflicts on Conversation so the next turn retains full conflict context.
    - Forces status='clarifying' whenever conflicts or missing_fields is non-empty.
    - Transitions to status='ready' only when no conflicts and no essential fields are missing.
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

    if is_active_requirement:
        # Preserve prior confirmed requirements while a contradiction is unresolved.
        if not conflicts:
            merged_summary = dict(conversation.requirement_summary or {})
            for key, value in (result.collected_requirements or {}).items():
                merged_summary[key] = value
            conversation.requirement_summary = merged_summary
            conversation.pending_conflicts = []
        else:
            conversation.pending_conflicts = conflicts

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
    else:
        needs_clarification = False
        questions = []
        conflicts = []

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


def _process_chat_message(
    user,
    user_text: str,
    conversation_id=None,
) -> tuple[Response | None, dict | None]:
    """Validate ownership, call AI service, enforce readiness gate, and save atomically."""
    try:
        with transaction.atomic():
            if conversation_id:
                conversation = get_object_or_404(
                    Conversation,
                    id=conversation_id,
                    user=user,
                )
            else:
                title = user_text[:60] if len(user_text) <= 60 else f'{user_text[:57]}...'
                conversation = Conversation.objects.create(user=user, title=title)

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

            needs_clarification, questions, conflicts = _apply_requirement_state(conversation, result)

            assistant_message = Message.objects.create(
                conversation=conversation,
                role=Message.Role.ASSISTANT,
                content=result.reply,
                needs_clarification=needs_clarification,
                clarification_questions=questions,
            )
    except AIServiceError as exc:
        return (
            Response(
                {'detail': str(exc) or 'AI service failed to generate a reply.'},
                status=status.HTTP_502_BAD_GATEWAY,
            ),
            None,
        )

    return None, {
        'conversation_id': str(conversation.id),
        'requirement_status': conversation.requirement_status,
        'requirement_summary': conversation.requirement_summary,
        'missing_fields': conversation.missing_fields,
        'conflicts': conflicts,
        'needs_clarification': assistant_message.needs_clarification,
        'clarification_questions': assistant_message.clarification_questions,
        'user_message': MessageSerializer(user_message).data,
        'reply': MessageSerializer(assistant_message).data,
    }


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
        token, _ = Token.objects.get_or_create(user=user)
        return Response(
            {
                'token': token.key,
                'user': UserSerializer(user).data,
            },
            status=status.HTTP_201_CREATED,
        )


class LoginView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = AuthTokenSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data['user']
        token, _ = Token.objects.get_or_create(user=user)
        return Response(
            {
                'token': token.key,
                'user': UserSerializer(user).data,
            },
            status=status.HTTP_200_OK,
        )


class MeView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response(UserSerializer(request.user).data, status=status.HTTP_200_OK)


class ConversationListCreateView(generics.ListCreateAPIView):
    """List the authenticated user's conversations or create a new one."""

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
    """Reopen, update, or delete one of the authenticated user's conversations."""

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
    """Fetch messages chronologically for a user's conversation or send a new message to it."""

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


def _format_sse_event(payload: dict) -> str:
    return f'data: {json.dumps(payload)}\n\n'


class ChatMessageStreamView(APIView):
    """Stream AI reply chunks over SSE, update requirement state, and persist both messages."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = ChatRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user_text = serializer.validated_data['message']
        conversation_id = serializer.validated_data.get('conversation_id')
        created_new_conversation = False

        if conversation_id:
            conversation = get_object_or_404(
                Conversation,
                id=conversation_id,
                user=request.user,
            )
        else:
            title = user_text[:60] if len(user_text) <= 60 else f'{user_text[:57]}...'
            conversation = Conversation.objects.create(user=request.user, title=title)
            created_new_conversation = True

        history = _get_recent_history(conversation)
        requirement_state = _get_requirement_state(conversation)

        user_message = Message.objects.create(
            conversation=conversation,
            role=Message.Role.USER,
            content=user_text,
        )

        def event_stream():
            collected_chunks: list[str] = []
            yield _format_sse_event({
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
                    collected_chunks.append(chunk)
                    yield _format_sse_event({'type': 'delta', 'text': chunk})
            except AIServiceError as exc:
                if created_new_conversation:
                    conversation.delete()
                else:
                    user_message.delete()
                yield _format_sse_event({
                    'type': 'error',
                    'detail': str(exc) or 'AI service failed to stream a reply.',
                })
                return

            full_reply = ''.join(collected_chunks).strip()

            state_result = analyze_requirement_state(
                user_message=user_text,
                assistant_reply=full_reply,
                history=history,
                requirement_state=requirement_state,
            )
            needs_clarification, questions, conflicts = _apply_requirement_state(conversation, state_result)

            assistant_message = Message.objects.create(
                conversation=conversation,
                role=Message.Role.ASSISTANT,
                content=full_reply,
                needs_clarification=needs_clarification,
                clarification_questions=questions,
            )

            yield _format_sse_event({
                'type': 'done',
                'conversation_id': str(conversation.id),
                'requirement_status': conversation.requirement_status,
                'requirement_summary': conversation.requirement_summary,
                'missing_fields': conversation.missing_fields,
                'conflicts': conflicts,
                'needs_clarification': assistant_message.needs_clarification,
                'clarification_questions': assistant_message.clarification_questions,
                'reply': MessageSerializer(assistant_message).data,
            })

        response = StreamingHttpResponse(
            event_stream(),
            content_type='text/event-stream',
        )
        response['Cache-Control'] = 'no-cache'
        response['X-Accel-Buffering'] = 'no'
        return response


class ChatMessageView(APIView):
    """Send a chat message; creates a new conversation owned by request.user if omitted."""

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
