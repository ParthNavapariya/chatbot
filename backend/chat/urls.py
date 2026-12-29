from django.urls import path

from .views import (
    ChatMessageStreamView,
    ChatMessageView,
    ConversationDetailView,
    ConversationListCreateView,
    ConversationMessagesView,
)

urlpatterns = [
    path('conversations/', ConversationListCreateView.as_view(), name='conversation-list-create'),
    path('conversations/<uuid:pk>/', ConversationDetailView.as_view(), name='conversation-detail'),
    path('conversations/<uuid:pk>/messages/', ConversationMessagesView.as_view(), name='conversation-messages'),
    path('messages/', ChatMessageView.as_view(), name='chat-message'),
    path('messages/stream/', ChatMessageStreamView.as_view(), name='chat-message-stream'),
]
