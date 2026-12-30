import uuid
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


# Stores each chat session belonging to a user.
class Conversation(models.Model):
    class RequirementStatus(models.TextChoices):
        IDLE = 'idle', 'Idle'
        CLARIFYING = 'clarifying', 'Clarifying'
        READY = 'ready', 'Ready'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='conversations',
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=255, default='New Chat')

    # Tracks requirement clarification progress across turns.
    requirement_status = models.CharField(
        max_length=20,
        choices=RequirementStatus.choices,
        default=RequirementStatus.IDLE,
    )
    requirement_summary = models.JSONField(default=dict, blank=True)
    missing_fields = models.JSONField(default=list, blank=True)
    pending_conflicts = models.JSONField(default=list, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']  # Show newest chats first

    def __str__(self):
        return self.title


# Stores every message inside a conversation (user, assistant, or system).
class Message(models.Model):
    class Role(models.TextChoices):
        SYSTEM = 'system', 'System'
        USER = 'user', 'User'
        ASSISTANT = 'assistant', 'Assistant'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name='messages',
    )
    role = models.CharField(max_length=20, choices=Role.choices)
    content = models.TextField()

    # Used by the clarification workflow when the AI needs more details.
    needs_clarification = models.BooleanField(default=False)
    clarification_questions = models.JSONField(default=list, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']  # Keep messages in oldest-to-newest order

    def __str__(self):
        return f'{self.role}: {self.content[:40]}'


# Stores generated user stories, acceptance criteria, and refinement history.
class UserStory(models.Model):
    class Priority(models.TextChoices):
        HIGH = 'high', 'High'
        MEDIUM = 'medium', 'Medium'
        LOW = 'low', 'Low'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name='user_stories',
    )
    story_code = models.CharField(max_length=30)
    epic = models.CharField(max_length=255)
    user_story = models.TextField()
    objective = models.TextField()
    functional_requirements = models.JSONField(default=list, blank=True)
    acceptance_criteria = models.JSONField(default=list, blank=True)
    dependencies = models.JSONField(default=list, blank=True)
    edge_cases = models.JSONField(default=list, blank=True)
    negative_scenarios = models.JSONField(default=list, blank=True)
    validation_requirements = models.JSONField(default=list, blank=True)
    assumptions = models.JSONField(default=list, blank=True)
    priority = models.CharField(
        max_length=20,
        choices=Priority.choices,
        default=Priority.MEDIUM,
    )
    duplicate_warnings = models.JSONField(default=list, blank=True)
    version = models.PositiveIntegerField(default=1)
    refinement_history = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['created_at', 'story_code', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['conversation', 'story_code'],
                name='unique_story_code_per_conversation',
            ),
        ]

    def __str__(self):
        return f'{self.story_code}: {self.epic}'


class RequirementVersionQuerySet(models.QuerySet):
    """Blocks bulk overwrites and deletes so historical requirement versions stay immutable."""

    def update(self, **kwargs):
        allowed_fields = {'status'}
        if not kwargs or set(kwargs.keys()) != allowed_fields:
            raise ValidationError(
                'Requirement versions are immutable; only status transitions are permitted.'
            )
        if kwargs['status'] not in {
            RequirementVersion.Status.SUPERSEDED,
            RequirementVersion.Status.ARCHIVED,
        }:
            raise ValidationError('Invalid version status transition.')
        return super().update(**kwargs)

    def delete(self):
        raise ValidationError('Requirement versions are immutable and cannot be deleted.')


# Stores immutable snapshots of project requirements and user stories per version.
class RequirementVersion(models.Model):
    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active'
        SUPERSEDED = 'superseded', 'Superseded'
        ARCHIVED = 'archived', 'Archived'

    class Source(models.TextChoices):
        MANUAL = 'manual', 'Manual'
        EDIT = 'edit', 'Edit'
        GENERATION = 'generation', 'Generation'
        REFINEMENT = 'refinement', 'Refinement'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name='requirement_versions',
    )
    version_number = models.PositiveIntegerField()
    content = models.TextField(blank=True, default='')
    structured_content = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    source = models.CharField(
        max_length=20,
        choices=Source.choices,
        default=Source.MANUAL,
    )
    change_note = models.CharField(max_length=500, blank=True, default='')
    content_hash = models.CharField(max_length=64, blank=True, default='')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_requirement_versions',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = RequirementVersionQuerySet.as_manager()

    class Meta:
        ordering = ['-version_number', '-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['conversation', 'version_number'],
                name='unique_version_number_per_conversation',
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError(
                'Requirement versions are immutable and cannot be modified after creation.'
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('Requirement versions are immutable and cannot be deleted.')

    def __str__(self):
        return f'{self.conversation_id} v{self.version_number} ({self.status})'
