from django.contrib.auth import get_user_model
from rest_framework import serializers

from .models import Conversation, Message, RequirementVersion, UserStory
from .versioning import verify_version_integrity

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


# Validates updates to an AI-generated requirement message while preserving Markdown.
class MessageContentUpdateSerializer(serializers.Serializer):
    content = serializers.CharField(
        required=True,
        allow_blank=False,
        trim_whitespace=False,
        max_length=100000,
    )

    def to_internal_value(self, data):
        if not isinstance(data, dict):
            raise serializers.ValidationError({'content': 'Invalid request body; expected a JSON object.'})
        if 'content' in data and not isinstance(data['content'], str):
            raise serializers.ValidationError({'content': 'Content must be a string.'})
        return super().to_internal_value(data)

    def validate_content(self, value):
        normalized = value.replace('\r\n', '\n').replace('\r', '\n')
        if not normalized.strip():
            raise serializers.ValidationError('Content cannot be blank or whitespace only.')
        return normalized

    def update(self, instance, validated_data):
        instance.content = validated_data['content']
        instance.save(update_fields=['content'])
        return instance


# Serializes a saved UserStory with acceptance criteria and refinement history.
class UserStorySerializer(serializers.ModelSerializer):
    class Meta:
        model = UserStory
        fields = [
            'id',
            'story_code',
            'epic',
            'user_story',
            'objective',
            'functional_requirements',
            'acceptance_criteria',
            'dependencies',
            'edge_cases',
            'negative_scenarios',
            'validation_requirements',
            'assumptions',
            'priority',
            'duplicate_warnings',
            'version',
            'refinement_history',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields


# Validates input for generating user stories from business requirements.
class UserStoryGenerateSerializer(serializers.Serializer):
    requirements = serializers.CharField(
        required=False,
        allow_blank=True,
        trim_whitespace=True,
        max_length=50000,
    )

    def to_internal_value(self, data):
        if not isinstance(data, dict):
            raise serializers.ValidationError({'requirements': 'Invalid request body; expected a JSON object.'})
        if 'requirements' in data and data['requirements'] is not None and not isinstance(data['requirements'], str):
            raise serializers.ValidationError({'requirements': 'Requirements must be a string.'})
        return super().to_internal_value(data)


# Validates stakeholder feedback for refining an existing user story.
class UserStoryRefineSerializer(serializers.Serializer):
    feedback = serializers.CharField(
        required=True,
        allow_blank=False,
        trim_whitespace=True,
        max_length=5000,
    )

    def to_internal_value(self, data):
        if not isinstance(data, dict):
            raise serializers.ValidationError({'feedback': 'Invalid request body; expected a JSON object.'})
        if 'feedback' in data and not isinstance(data['feedback'], str):
            raise serializers.ValidationError({'feedback': 'Feedback must be a string.'})
        return super().to_internal_value(data)


# Serializes an immutable requirement version snapshot with integrity status.
class RequirementVersionSerializer(serializers.ModelSerializer):
    project_id = serializers.UUIDField(source='conversation_id', read_only=True)
    verification_status = serializers.SerializerMethodField()

    class Meta:
        model = RequirementVersion
        fields = [
            'id',
            'project_id',
            'version_number',
            'content',
            'structured_content',
            'status',
            'source',
            'change_note',
            'content_hash',
            'verification_status',
            'created_by',
            'created_at',
        ]
        read_only_fields = fields

    def get_verification_status(self, obj):
        return 'verified' if verify_version_integrity(obj)['verified'] else 'integrity_error'


# Validates input when creating a new immutable requirement version snapshot.
class RequirementVersionCreateSerializer(serializers.Serializer):
    content = serializers.CharField(
        required=False,
        allow_blank=True,
        trim_whitespace=False,
        max_length=200000,
    )
    structured_content = serializers.DictField(required=False)
    change_note = serializers.CharField(
        required=False,
        allow_blank=True,
        trim_whitespace=True,
        max_length=500,
    )

    def to_internal_value(self, data):
        if not isinstance(data, dict):
            raise serializers.ValidationError({'detail': 'Invalid request body; expected a JSON object.'})
        if 'content' in data and data['content'] is not None and not isinstance(data['content'], str):
            raise serializers.ValidationError({'content': 'Content must be a string.'})
        if (
            'structured_content' in data
            and data['structured_content'] is not None
            and not isinstance(data['structured_content'], dict)
        ):
            raise serializers.ValidationError({'structured_content': 'structured_content must be a JSON object.'})
        if (
            'change_note' in data
            and data['change_note'] is not None
            and not isinstance(data['change_note'], str)
        ):
            raise serializers.ValidationError({'change_note': 'change_note must be a string.'})
        return super().to_internal_value(data)
