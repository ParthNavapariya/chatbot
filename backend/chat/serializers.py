from django.contrib.auth import get_user_model
from rest_framework import serializers

from .models import Conversation, Message

User = get_user_model()


# Basic user details returned by login, register, and /api/auth/me/.
class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['id', 'username']
        read_only_fields = ['id', 'username']


# Validates new user signup data.
class RegisterSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150, trim_whitespace=True)
    password = serializers.CharField(write_only=True, min_length=6)

    def validate_username(self, value):
        if User.objects.filter(username=value).exists():
            raise serializers.ValidationError('A user with this username already exists.')
        return value

    def create(self, validated_data):
        return User.objects.create_user(
            username=validated_data['username'],
            password=validated_data['password'],
        )


# Formats a single chat message.
class MessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = Message
        fields = [
            'id',
            'role',
            'content',
            'needs_clarification',
            'clarification_questions',
            'created_at',
        ]
        read_only_fields = [
            'id',
            'needs_clarification',
            'clarification_questions',
            'created_at',
        ]


# Formats a conversation item for the sidebar list.
class ConversationSerializer(serializers.ModelSerializer):
    message_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Conversation
        fields = [
            'id',
            'title',
            'requirement_status',
            'requirement_summary',
            'missing_fields',
            'pending_conflicts',
            'message_count',
            'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'id',
            'requirement_status',
            'requirement_summary',
            'missing_fields',
            'pending_conflicts',
            'message_count',
            'created_at',
            'updated_at',
        ]


# Formats a full conversation along with all its messages.
class ConversationDetailSerializer(serializers.ModelSerializer):
    message_count = serializers.IntegerField(read_only=True, default=0)
    messages = MessageSerializer(many=True, read_only=True)

    class Meta:
        model = Conversation
        fields = [
            'id',
            'title',
            'requirement_status',
            'requirement_summary',
            'missing_fields',
            'pending_conflicts',
            'message_count',
            'created_at',
            'updated_at',
            'messages',
        ]
        read_only_fields = [
            'id',
            'requirement_status',
            'requirement_summary',
            'missing_fields',
            'pending_conflicts',
            'message_count',
            'created_at',
            'updated_at',
            'messages',
        ]


# Validates an incoming chat prompt from the user.
class ChatRequestSerializer(serializers.Serializer):
    message = serializers.CharField(
        allow_blank=False,
        trim_whitespace=True,
        max_length=10000,
    )
    conversation_id = serializers.UUIDField(required=False, allow_null=True)
