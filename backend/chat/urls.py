from django.urls import path

from .views import (
    ChatMessageStreamCancelView,
    ChatMessageStreamView,
    ChatMessageView,
    ConversationDetailView,
    ConversationListCreateView,
    ConversationMessagesView,
    MessageDetailUpdateView,
    RequirementVersionCompareView,
    RequirementVersionDetailView,
    RequirementVersionListCreateView,
    UserStoryDetailView,
    UserStoryListGenerateView,
    UserStoryRefineView,
)

urlpatterns = [
    path('conversations/', ConversationListCreateView.as_view(), name='conversation-list-create'),
    path('conversations/<uuid:pk>/', ConversationDetailView.as_view(), name='conversation-detail'),
    path('conversations/<uuid:pk>/messages/', ConversationMessagesView.as_view(), name='conversation-messages'),
    path(
        'conversations/<uuid:conversation_id>/messages/<uuid:pk>/',
        MessageDetailUpdateView.as_view(),
        name='conversation-message-detail',
    ),
    path(
        'conversations/<uuid:conversation_id>/stories/',
        UserStoryListGenerateView.as_view(),
        name='conversation-story-list-generate',
    ),
    path(
        'conversations/<uuid:conversation_id>/stories/<uuid:pk>/',
        UserStoryDetailView.as_view(),
        name='conversation-story-detail',
    ),
    path(
        'conversations/<uuid:conversation_id>/stories/<uuid:pk>/refine/',
        UserStoryRefineView.as_view(),
        name='conversation-story-refine',
    ),
    path(
        'conversations/<uuid:conversation_id>/versions/',
        RequirementVersionListCreateView.as_view(),
        name='conversation-version-list-create',
    ),
    path(
        'conversations/<uuid:conversation_id>/versions/compare/',
        RequirementVersionCompareView.as_view(),
        name='conversation-version-compare',
    ),
    path(
        'conversations/<uuid:conversation_id>/versions/<uuid:pk>/',
        RequirementVersionDetailView.as_view(),
        name='conversation-version-detail',
    ),
    path('messages/', ChatMessageView.as_view(), name='chat-message'),
    path('messages/stream/', ChatMessageStreamView.as_view(), name='chat-message-stream'),
    path('messages/stream/cancel/', ChatMessageStreamCancelView.as_view(), name='chat-message-stream-cancel'),
]
