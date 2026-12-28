from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import Count
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, permissions, status
from rest_framework.authtoken.models import Token
from rest_framework.authtoken.serializers import AuthTokenSerializer
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Conversation, Message, Requirement
from .permissions import IsAdminApprover, IsOwnerOrAdmin
from .serializers import (
    ChatRequestSerializer,
    ConversationDetailSerializer,
    ConversationSerializer,
    MessageSerializer,
    RegisterSerializer,
    RequirementRejectSerializer,
    RequirementSerializer,
    UserSerializer,
)
from .services import AIServiceError, generate_chat_result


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


def _process_chat_message(
    user,
    user_text: str,
    conversation_id=None,
) -> tuple[Response | None, dict | None]:
    """Validate user ownership, call AI service, and persist user+assistant messages atomically."""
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

            user_message = Message.objects.create(
                conversation=conversation,
                role=Message.Role.USER,
                content=user_text,
            )

            result = generate_chat_result(user_message=user_text, history=history)

            assistant_message = Message.objects.create(
                conversation=conversation,
                role=Message.Role.ASSISTANT,
                content=result.reply,
                needs_clarification=result.needs_clarification,
                clarification_questions=result.clarification_questions,
            )
            conversation.save(update_fields=['updated_at'])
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


class RequirementListCreateView(generics.ListCreateAPIView):
    """List or create project requirements (admins see all; users see their own)."""

    serializer_class = RequirementSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = Requirement.objects.select_related('conversation', 'approved_by')
        if not self.request.user.is_staff:
            queryset = queryset.filter(user=self.request.user)
        conversation_id = self.request.query_params.get('conversation_id')
        if conversation_id:
            queryset = queryset.filter(conversation_id=conversation_id)
        req_status = self.request.query_params.get('status')
        if req_status:
            queryset = queryset.filter(status=req_status)
        return queryset.order_by('-updated_at', '-created_at')

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class RequirementDetailView(generics.RetrieveUpdateDestroyAPIView):
    """View, update, or delete a single requirement (owner or admin)."""

    serializer_class = RequirementSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdmin]

    def get_queryset(self):
        queryset = Requirement.objects.select_related('conversation', 'approved_by')
        if self.request.user.is_staff:
            return queryset
        return queryset.filter(user=self.request.user)


class RequirementSubmitView(APIView):
    """Submit an own draft, confirmed, or rejected requirement for admin approval."""

    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdmin]

    def post(self, request, pk):
        queryset = Requirement.objects.select_related('conversation', 'approved_by')
        if not request.user.is_staff:
            queryset = queryset.filter(user=request.user)
        requirement = get_object_or_404(queryset, id=pk)
        self.check_object_permissions(request, requirement)

        allowed_from = {
            Requirement.Status.DRAFT,
            Requirement.Status.CONFIRMED,
            Requirement.Status.REJECTED,
        }
        if requirement.status not in allowed_from:
            return Response(
                {'detail': f'Cannot submit a requirement with status "{requirement.status}".'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        requirement.status = Requirement.Status.PENDING
        requirement.approved_by = None
        requirement.approved_at = None
        requirement.rejection_reason = ''
        requirement.save(
            update_fields=[
                'status',
                'approved_by',
                'approved_at',
                'rejection_reason',
                'updated_at',
            ]
        )
        return Response(RequirementSerializer(requirement).data, status=status.HTTP_200_OK)


class RequirementApproveView(APIView):
    """Approve a pending requirement (admin/staff only)."""

    permission_classes = [IsAdminApprover]

    def post(self, request, pk):
        requirement = get_object_or_404(
            Requirement.objects.select_related('conversation', 'approved_by'),
            id=pk,
        )
        if requirement.status != Requirement.Status.PENDING:
            return Response(
                {'detail': 'Only pending requirements can be approved.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        requirement.status = Requirement.Status.APPROVED
        requirement.approved_by = request.user
        requirement.approved_at = timezone.now()
        requirement.rejection_reason = ''
        requirement.save(
            update_fields=[
                'status',
                'approved_by',
                'approved_at',
                'rejection_reason',
                'updated_at',
            ]
        )
        return Response(RequirementSerializer(requirement).data, status=status.HTTP_200_OK)


class RequirementRejectView(APIView):
    """Reject a pending requirement with a reason (admin/staff only)."""

    permission_classes = [IsAdminApprover]

    def post(self, request, pk):
        requirement = get_object_or_404(
            Requirement.objects.select_related('conversation', 'approved_by'),
            id=pk,
        )
        if requirement.status != Requirement.Status.PENDING:
            return Response(
                {'detail': 'Only pending requirements can be rejected.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = RequirementRejectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        requirement.status = Requirement.Status.REJECTED
        requirement.approved_by = request.user
        requirement.approved_at = timezone.now()
        requirement.rejection_reason = serializer.validated_data['rejection_reason']
        requirement.save(
            update_fields=[
                'status',
                'approved_by',
                'approved_at',
                'rejection_reason',
                'updated_at',
            ]
        )
        return Response(RequirementSerializer(requirement).data, status=status.HTTP_200_OK)


class ConversationRequirementsView(generics.ListCreateAPIView):
    """List or create requirements associated with a specific owned conversation."""

    serializer_class = RequirementSerializer
    permission_classes = [permissions.IsAuthenticated]

    def _get_conversation(self):
        return get_object_or_404(
            Conversation,
            id=self.kwargs['pk'],
            user=self.request.user,
        )

    def get_queryset(self):
        conversation = self._get_conversation()
        return conversation.requirements.filter(user=self.request.user).order_by(
            '-updated_at',
            '-created_at',
        )

    def perform_create(self, serializer):
        conversation = self._get_conversation()
        serializer.save(user=self.request.user, conversation=conversation)
