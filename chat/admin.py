from django.contrib import admin

from .models import Conversation, Message, Requirement


class MessageInline(admin.TabularInline):
    model = Message
    extra = 0
    readonly_fields = ('id', 'role', 'content', 'created_at')


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ('title', 'user', 'id', 'created_at', 'updated_at')
    list_filter = ('user',)
    search_fields = ('title', 'user__username')
    inlines = [MessageInline]


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display = ('conversation', 'role', 'needs_clarification', 'short_content', 'created_at')
    list_filter = ('role', 'needs_clarification', 'created_at')
    search_fields = ('content',)

    @admin.display(description='Content')
    def short_content(self, obj: Message) -> str:
        return obj.content[:60]


@admin.register(Requirement)
class RequirementAdmin(admin.ModelAdmin):
    list_display = ('title', 'user', 'conversation', 'status', 'approved_by', 'approved_at', 'updated_at')
    list_filter = ('status', 'user', 'approved_by')
    search_fields = ('title', 'description', 'rejection_reason', 'user__username')
