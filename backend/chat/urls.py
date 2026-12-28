from django.urls import path

from .views import (
    ChatMessageView,
    ConversationDetailView,
    ConversationListCreateView,
    ConversationMessagesView,
    ConversationRequirementsView,
    RequirementApproveView,
    RequirementDetailView,
    RequirementListCreateView,
    RequirementRejectView,
    RequirementSubmitView,
)

urlpatterns = [
    path('conversations/', ConversationListCreateView.as_view(), name='conversation-list-create'),
    path('conversations/<uuid:pk>/', ConversationDetailView.as_view(), name='conversation-detail'),
    path('conversations/<uuid:pk>/messages/', ConversationMessagesView.as_view(), name='conversation-messages'),
    path('conversations/<uuid:pk>/requirements/', ConversationRequirementsView.as_view(), name='conversation-requirements'),
    path('messages/', ChatMessageView.as_view(), name='chat-message'),
    path('requirements/', RequirementListCreateView.as_view(), name='requirement-list-create'),
    path('requirements/<uuid:pk>/', RequirementDetailView.as_view(), name='requirement-detail'),
    path('requirements/<uuid:pk>/submit/', RequirementSubmitView.as_view(), name='requirement-submit'),
    path('requirements/<uuid:pk>/approve/', RequirementApproveView.as_view(), name='requirement-approve'),
    path('requirements/<uuid:pk>/reject/', RequirementRejectView.as_view(), name='requirement-reject'),
]
