from django.contrib.auth import get_user_model
from rest_framework import serializers

from .models import Conversation, Message, Requirement

User = get_user_model()


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ('id', 'username', 'is_staff')
        read_only_fields = ('id', 'username', 'is_staff')


class RegisterSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150, trim_whitespace=True)
    password = serializers.CharField(write_only=True, min_length=6)

    def validate_username(self, value: str) -> str:
        if User.objects.filter(username=value).exists():
            raise serializers.ValidationError('A user with this username already exists.')
        return value

    def create(self, validated_data):
        return User.objects.create_user(
            username=validated_data['username'],
            password=validated_data['password'],
        )


class MessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = Message
        fields = (
            'id',
            'role',
            'content',
            'needs_clarification',
            'clarification_questions',
            'created_at',
        )
        read_only_fields = (
            'id',
            'needs_clarification',
            'clarification_questions',
            'created_at',
        )


class ConversationSerializer(serializers.ModelSerializer):
    message_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Conversation
        fields = ('id', 'title', 'message_count', 'created_at', 'updated_at')
        read_only_fields = ('id', 'message_count', 'created_at', 'updated_at')


class ConversationDetailSerializer(ConversationSerializer):
    messages = MessageSerializer(many=True, read_only=True)

    class Meta(ConversationSerializer.Meta):
        fields = (*ConversationSerializer.Meta.fields, 'messages')


class ChatRequestSerializer(serializers.Serializer):
    message = serializers.CharField(
        allow_blank=False,
        trim_whitespace=True,
        max_length=10000,
    )
    conversation_id = serializers.UUIDField(required=False, allow_null=True)


class RequirementSerializer(serializers.ModelSerializer):
    approved_by_username = serializers.CharField(
        source='approved_by.username',
        read_only=True,
        default=None,
    )

    class Meta:
        model = Requirement
        fields = (
            'id',
            'conversation',
            'title',
            'description',
            'status',
            'approved_by',
            'approved_by_username',
            'approved_at',
            'rejection_reason',
            'created_at',
            'updated_at',
        )
        read_only_fields = (
            'id',
            'approved_by',
            'approved_by_username',
            'approved_at',
            'rejection_reason',
            'created_at',
            'updated_at',
        )

    def validate_status(self, value: str) -> str:
        restricted = {
            Requirement.Status.PENDING,
            Requirement.Status.APPROVED,
            Requirement.Status.REJECTED,
        }
        if value in restricted:
            raise serializers.ValidationError(
                'Use the /submit/, /approve/, or /reject/ endpoints to change approval status.'
            )
        return value

    def validate_conversation(self, value):
        if value is None:
            return value
        request = self.context.get('request')
        if request is not None and not request.user.is_staff and value.user_id != request.user.id:
            raise serializers.ValidationError('You can only link requirements to your own conversations.')
        return value


class RequirementRejectSerializer(serializers.Serializer):
    rejection_reason = serializers.CharField(
        allow_blank=False,
        trim_whitespace=True,
        max_length=1000,
    )
