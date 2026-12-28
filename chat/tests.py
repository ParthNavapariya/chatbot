import json
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from .models import Conversation, Message, Requirement
from .services import AIServiceError, ChatReplyResult, generate_chat_result, generate_reply

User = get_user_model()


def _create_user_and_token(username: str, password: str = 'testpass123'):
    user = User.objects.create_user(username=username, password=password)
    token, _ = Token.objects.get_or_create(user=user)
    return user, token


@override_settings(AI_PROVIDER='echo')
class ChatbotAPITests(APITestCase):
    def setUp(self):
        self.user, self.token = _create_user_and_token('alice')
        self.other_user, self.other_token = _create_user_and_token('bob')
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.token.key}')

    def test_health_check_is_public(self):
        self.client.credentials()
        response = self.client.get(reverse('health-check'))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['status'], 'ok')
        self.assertEqual(response.data['database'], 'ok')
        self.assertEqual(response.data['ai_provider'], 'echo')

    def test_unauthenticated_requests_are_rejected(self):
        self.client.credentials()
        conversation = Conversation.objects.create(user=self.user, title='Private')

        self.assertEqual(
            self.client.get(reverse('conversation-list-create')).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self.client.get(
                reverse('conversation-detail', kwargs={'pk': conversation.id})
            ).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self.client.post(
                reverse('chat-message'),
                {'message': 'Hi'},
                format='json',
            ).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

    def test_register_login_and_me(self):
        self.client.credentials()
        register_response = self.client.post(
            reverse('auth-register'),
            {'username': 'charlie', 'password': 'password123'},
            format='json',
        )
        self.assertEqual(register_response.status_code, status.HTTP_201_CREATED)
        self.assertIn('token', register_response.data)
        self.assertEqual(register_response.data['user']['username'], 'charlie')

        login_response = self.client.post(
            reverse('auth-login'),
            {'username': 'charlie', 'password': 'password123'},
            format='json',
        )
        self.assertEqual(login_response.status_code, status.HTTP_200_OK)
        self.assertEqual(login_response.data['token'], register_response.data['token'])

        self.client.credentials(HTTP_AUTHORIZATION=f"Token {login_response.data['token']}")
        me_response = self.client.get(reverse('auth-me'))
        self.assertEqual(me_response.status_code, status.HTTP_200_OK)
        self.assertEqual(me_response.data['username'], 'charlie')
        self.assertFalse(me_response.data['is_staff'])

    def test_send_message_creates_owned_conversation_and_reply(self):
        response = self.client.post(
            reverse('chat-message'),
            {'message': 'Hello chatbot'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn('conversation_id', response.data)
        self.assertFalse(response.data['needs_clarification'])
        self.assertEqual(response.data['clarification_questions'], [])
        self.assertEqual(response.data['user_message']['role'], Message.Role.USER)
        self.assertEqual(response.data['reply']['role'], Message.Role.ASSISTANT)

        conversation = Conversation.objects.get(id=response.data['conversation_id'])
        self.assertEqual(conversation.user, self.user)
        self.assertEqual(conversation.messages.count(), 2)

    def test_send_message_continues_existing_conversation(self):
        conversation = Conversation.objects.create(user=self.user, title='Test Chat')
        response = self.client.post(
            reverse('chat-message'),
            {
                'conversation_id': str(conversation.id),
                'message': 'Follow-up question',
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['conversation_id'], str(conversation.id))
        self.assertEqual(conversation.messages.count(), 2)

    def test_reopen_conversation_displays_messages_chronologically(self):
        conversation = Conversation.objects.create(user=self.user, title='History Chat')
        base_time = timezone.now() - timedelta(minutes=10)

        msg1 = Message.objects.create(
            conversation=conversation,
            role=Message.Role.USER,
            content='First message',
        )
        msg2 = Message.objects.create(
            conversation=conversation,
            role=Message.Role.ASSISTANT,
            content='First reply',
        )
        msg3 = Message.objects.create(
            conversation=conversation,
            role=Message.Role.USER,
            content='Second message',
        )
        Message.objects.filter(id=msg1.id).update(created_at=base_time)
        Message.objects.filter(id=msg2.id).update(created_at=base_time + timedelta(seconds=5))
        Message.objects.filter(id=msg3.id).update(created_at=base_time + timedelta(seconds=10))

        detail_response = self.client.get(
            reverse('conversation-detail', kwargs={'pk': conversation.id})
        )
        self.assertEqual(detail_response.status_code, status.HTTP_200_OK)
        self.assertEqual(detail_response.data['message_count'], 3)
        self.assertEqual(
            [m['content'] for m in detail_response.data['messages']],
            ['First message', 'First reply', 'Second message'],
        )

        messages_response = self.client.get(
            reverse('conversation-messages', kwargs={'pk': conversation.id})
        )
        self.assertEqual(messages_response.status_code, status.HTTP_200_OK)
        self.assertEqual(messages_response.data['count'], 3)
        self.assertEqual(
            [m['content'] for m in messages_response.data['results']],
            ['First message', 'First reply', 'Second message'],
        )

    def test_users_can_access_only_their_own_conversation_history(self):
        alice_chat = Conversation.objects.create(user=self.user, title="Alice's Chat")
        Message.objects.create(
            conversation=alice_chat,
            role=Message.Role.USER,
            content="Alice's secret",
        )
        bob_chat = Conversation.objects.create(user=self.other_user, title="Bob's Chat")

        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.other_token.key}')

        list_response = self.client.get(reverse('conversation-list-create'))
        self.assertEqual(list_response.status_code, status.HTTP_200_OK)
        self.assertEqual(list_response.data['count'], 1)
        self.assertEqual(list_response.data['results'][0]['id'], str(bob_chat.id))

        self.assertEqual(
            self.client.get(
                reverse('conversation-detail', kwargs={'pk': alice_chat.id})
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.get(
                reverse('conversation-messages', kwargs={'pk': alice_chat.id})
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.post(
                reverse('conversation-messages', kwargs={'pk': alice_chat.id}),
                {'message': 'Sneaky message'},
                format='json',
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.post(
                reverse('chat-message'),
                {'conversation_id': str(alice_chat.id), 'message': 'Sneaky message'},
                format='json',
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.patch(
                reverse('conversation-detail', kwargs={'pk': alice_chat.id}),
                {'title': 'Hacked'},
                format='json',
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.delete(
                reverse('conversation-detail', kwargs={'pk': alice_chat.id})
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_nested_conversation_messages_list_and_post(self):
        conversation = Conversation.objects.create(user=self.user, title='Nested Chat')
        post_response = self.client.post(
            reverse('conversation-messages', kwargs={'pk': conversation.id}),
            {'message': 'Message via nested endpoint'},
            format='json',
        )
        self.assertEqual(post_response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(post_response.data['conversation_id'], str(conversation.id))

        get_response = self.client.get(
            reverse('conversation-messages', kwargs={'pk': conversation.id})
        )
        self.assertEqual(get_response.status_code, status.HTTP_200_OK)
        self.assertEqual(get_response.data['count'], 2)
        self.assertEqual(get_response.data['results'][0]['role'], Message.Role.USER)
        self.assertEqual(get_response.data['results'][1]['role'], Message.Role.ASSISTANT)

    def test_update_and_delete_own_conversation(self):
        conversation = Conversation.objects.create(user=self.user, title='Old Title')
        patch_response = self.client.patch(
            reverse('conversation-detail', kwargs={'pk': conversation.id}),
            {'title': 'Updated Title'},
            format='json',
        )
        self.assertEqual(patch_response.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_response.data['title'], 'Updated Title')

        delete_response = self.client.delete(
            reverse('conversation-detail', kwargs={'pk': conversation.id})
        )
        self.assertEqual(delete_response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(Conversation.objects.count(), 0)

    def test_invalid_message_and_missing_conversation(self):
        blank_response = self.client.post(
            reverse('chat-message'),
            {'message': '   '},
            format='json',
        )
        self.assertEqual(blank_response.status_code, status.HTTP_400_BAD_REQUEST)

        missing_response = self.client.post(
            reverse('chat-message'),
            {'conversation_id': str(uuid.uuid4()), 'message': 'Hello'},
            format='json',
        )
        self.assertEqual(missing_response.status_code, status.HTTP_404_NOT_FOUND)

    @override_settings(AI_MAX_HISTORY_MESSAGES=2)
    @patch(
        'chat.views.generate_chat_result',
        return_value=ChatReplyResult(reply='Context reply'),
    )
    def test_context_history_window_passes_recent_messages_chronologically(self, mock_generate):
        conversation = Conversation.objects.create(user=self.user, title='Context Window')
        base_time = timezone.now() - timedelta(minutes=5)

        messages = [
            (Message.Role.USER, 'Old user msg'),
            (Message.Role.ASSISTANT, 'Old assistant msg'),
            (Message.Role.USER, 'Recent user msg'),
            (Message.Role.ASSISTANT, 'Recent assistant msg'),
        ]
        for idx, (role, content) in enumerate(messages):
            msg = Message.objects.create(
                conversation=conversation,
                role=role,
                content=content,
            )
            Message.objects.filter(id=msg.id).update(
                created_at=base_time + timedelta(seconds=idx * 5)
            )

        response = self.client.post(
            reverse('chat-message'),
            {
                'conversation_id': str(conversation.id),
                'message': 'Latest question',
            },
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        mock_generate.assert_called_once_with(
            user_message='Latest question',
            history=[
                {'role': 'user', 'content': 'Recent user msg'},
                {'role': 'assistant', 'content': 'Recent assistant msg'},
            ],
        )

    @patch('chat.views.generate_chat_result', side_effect=AIServiceError('Provider timeout'))
    def test_ai_service_error_rolls_back_and_returns_502(self, _mock_generate):
        response = self.client.post(
            reverse('chat-message'),
            {'message': 'Trigger error'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertEqual(response.data['detail'], 'Provider timeout')
        self.assertEqual(Conversation.objects.count(), 0)
        self.assertEqual(Message.objects.count(), 0)


@override_settings(
    AI_PROVIDER='gemini',
    GEMINI_API_KEY='test-gemini-key',
    AI_MODEL='gemini-helium',
    AI_SYSTEM_PROMPT='Be brief.',
    AI_MAX_OUTPUT_TOKENS=256,
    AI_CLARIFICATION_ENABLED=True,
)
class GeminiIntegrationTests(APITestCase):
    def setUp(self):
        self.user, self.token = _create_user_and_token('gemini_user')
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.token.key}')

    @override_settings(AI_CLARIFICATION_ENABLED=False)
    @patch('chat.services.genai.Client')
    def test_gemini_single_turn_without_clarification(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client.interactions.create.return_value = SimpleNamespace(
            output_text='Hello from Gemini!'
        )
        mock_client_cls.return_value = mock_client

        response = self.client.post(
            reverse('chat-message'),
            {'message': 'Say hello'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['reply']['content'], 'Hello from Gemini!')
        self.assertFalse(response.data['needs_clarification'])
        self.assertEqual(response.data['clarification_questions'], [])

        mock_client_cls.assert_called_once_with(api_key='test-gemini-key')
        mock_client.interactions.create.assert_called_once_with(
            model='gemini-helium',
            input='Say hello',
            system_instruction='Be brief.',
            generation_config={'max_output_tokens': 256},
        )

    @patch('chat.services.genai.Client')
    def test_clarification_workflow_asks_then_answers_and_persists(self, mock_client_cls):
        mock_client = MagicMock()
        turn1_payload = json.dumps({
            'needs_clarification': True,
            'reply': 'Before I plan your app, could you clarify a couple of details?',
            'clarification_questions': [
                'Should it be a web app or mobile app?',
                'Who are the target users?',
            ],
        })
        turn2_payload = json.dumps({
            'needs_clarification': False,
            'reply': 'Here is a plan for your Django web app for freelancers.',
            'clarification_questions': [],
        })
        mock_client.interactions.create.side_effect = [
            SimpleNamespace(output_text=turn1_payload),
            SimpleNamespace(output_text=turn2_payload),
        ]
        mock_client_cls.return_value = mock_client

        # Turn 1: vague request triggers clarification questions
        first_res = self.client.post(
            reverse('chat-message'),
            {'message': 'Build me an app'},
            format='json',
        )
        self.assertEqual(first_res.status_code, status.HTTP_201_CREATED)
        self.assertTrue(first_res.data['needs_clarification'])
        self.assertEqual(len(first_res.data['clarification_questions']), 2)
        conversation_id = first_res.data['conversation_id']

        # Turn 2: user answers clarification questions in same conversation
        second_res = self.client.post(
            reverse('chat-message'),
            {
                'conversation_id': conversation_id,
                'message': 'A web app for freelancers using Django.',
            },
            format='json',
        )
        self.assertEqual(second_res.status_code, status.HTTP_201_CREATED)
        self.assertFalse(second_res.data['needs_clarification'])
        self.assertEqual(second_res.data['clarification_questions'], [])
        self.assertIn('freelancers', second_res.data['reply']['content'])

        # Verify Turn 2 passed Turn 1 context + structured response_format
        turn2_kwargs = mock_client.interactions.create.call_args_list[1].kwargs
        self.assertEqual(turn2_kwargs['response_format']['mime_type'], 'application/json')
        self.assertEqual(len(turn2_kwargs['input']), 3)

        # Reopen conversation and confirm clarification metadata persisted
        detail_res = self.client.get(
            reverse('conversation-detail', kwargs={'pk': conversation_id})
        )
        self.assertEqual(detail_res.status_code, status.HTTP_200_OK)
        self.assertTrue(detail_res.data['messages'][1]['needs_clarification'])
        self.assertEqual(len(detail_res.data['messages'][1]['clarification_questions']), 2)
        self.assertFalse(detail_res.data['messages'][3]['needs_clarification'])

    @patch('chat.services.genai.Client')
    def test_gemini_multi_turn_history_steps(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client.interactions.create.return_value = SimpleNamespace(
            output_text=json.dumps({
                'needs_clarification': False,
                'reply': 'Your name is Parth.',
                'clarification_questions': [],
            })
        )
        mock_client_cls.return_value = mock_client

        result = generate_chat_result(
            user_message='What is my name?',
            history=[
                {'role': 'user', 'content': 'Hi, my name is Parth.'},
                {'role': 'assistant', 'content': 'Nice to meet you, Parth!'},
            ],
        )
        self.assertEqual(result.reply, 'Your name is Parth.')
        call_kwargs = mock_client.interactions.create.call_args.kwargs
        self.assertEqual(
            call_kwargs['input'],
            [
                {'type': 'user_input', 'content': [{'type': 'text', 'text': 'Hi, my name is Parth.'}]},
                {'type': 'model_output', 'content': [{'type': 'text', 'text': 'Nice to meet you, Parth!'}]},
                {'type': 'user_input', 'content': [{'type': 'text', 'text': 'What is my name?'}]},
            ],
        )

    @patch('chat.services.genai.Client')
    def test_invalid_structured_json_raises_ai_service_error(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client.interactions.create.return_value = SimpleNamespace(
            output_text='not valid json'
        )
        mock_client_cls.return_value = mock_client

        with self.assertRaises(AIServiceError) as ctx:
            generate_reply('Build me something')
        self.assertIn('invalid structured response', str(ctx.exception))

    @override_settings(GEMINI_API_KEY='')
    def test_missing_api_key_returns_502_without_saving(self):
        response = self.client.post(
            reverse('chat-message'),
            {'message': 'Hello'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_502_BAD_GATEWAY)
        self.assertIn('GEMINI_API_KEY', response.data['detail'])
        self.assertEqual(Conversation.objects.count(), 0)
        self.assertEqual(Message.objects.count(), 0)

    @patch('chat.services.genai.Client')
    def test_gemini_sdk_exception_raises_ai_service_error(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client.interactions.create.side_effect = RuntimeError('Quota exceeded')
        mock_client_cls.return_value = mock_client

        with self.assertRaises(AIServiceError) as ctx:
            generate_reply('Hello')
        self.assertIn('Quota exceeded', str(ctx.exception))


class RequirementAPITests(APITestCase):
    def setUp(self):
        self.alice, self.alice_token = _create_user_and_token('req_alice')
        self.bob, self.bob_token = _create_user_and_token('req_bob')
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.alice_token.key}')
        self.alice_chat = Conversation.objects.create(user=self.alice, title='Portfolio Site')
        self.other_chat = Conversation.objects.create(user=self.alice, title='Blog App')

    def test_requirement_crud_and_conversation_association(self):
        # Create linked requirement via main endpoint
        create_res = self.client.post(
            reverse('requirement-list-create'),
            {
                'conversation': str(self.alice_chat.id),
                'title': 'Photo Gallery',
                'description': 'Responsive gallery grid with lightbox.',
                'status': Requirement.Status.CONFIRMED,
            },
            format='json',
        )
        self.assertEqual(create_res.status_code, status.HTTP_201_CREATED)
        req_id = create_res.data['id']
        self.assertEqual(create_res.data['conversation'], self.alice_chat.id)
        self.assertEqual(create_res.data['status'], Requirement.Status.CONFIRMED)

        # Create standalone requirement
        standalone_res = self.client.post(
            reverse('requirement-list-create'),
            {'title': 'Contact Form', 'description': 'Email validation required.'},
            format='json',
        )
        self.assertEqual(standalone_res.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(standalone_res.data['conversation'])
        self.assertEqual(standalone_res.data['status'], Requirement.Status.DRAFT)

        # List all own requirements
        list_res = self.client.get(reverse('requirement-list-create'))
        self.assertEqual(list_res.status_code, status.HTTP_200_OK)
        self.assertEqual(list_res.data['count'], 2)

        # Filter by conversation_id query param
        filtered_res = self.client.get(
            reverse('requirement-list-create'),
            {'conversation_id': str(self.alice_chat.id)},
        )
        self.assertEqual(filtered_res.status_code, status.HTTP_200_OK)
        self.assertEqual(filtered_res.data['count'], 1)
        self.assertEqual(filtered_res.data['results'][0]['id'], req_id)

        # Retrieve detail
        detail_res = self.client.get(reverse('requirement-detail', kwargs={'pk': req_id}))
        self.assertEqual(detail_res.status_code, status.HTTP_200_OK)
        self.assertEqual(detail_res.data['title'], 'Photo Gallery')

        # Update requirement
        patch_res = self.client.patch(
            reverse('requirement-detail', kwargs={'pk': req_id}),
            {'title': 'Photo Gallery v2', 'status': Requirement.Status.COMPLETED},
            format='json',
        )
        self.assertEqual(patch_res.status_code, status.HTTP_200_OK)
        self.assertEqual(patch_res.data['title'], 'Photo Gallery v2')
        self.assertEqual(patch_res.data['status'], Requirement.Status.COMPLETED)

        # Delete requirement
        delete_res = self.client.delete(reverse('requirement-detail', kwargs={'pk': req_id}))
        self.assertEqual(delete_res.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(Requirement.objects.filter(id=req_id).count(), 0)

    def test_nested_conversation_requirements_endpoint(self):
        post_res = self.client.post(
            reverse('conversation-requirements', kwargs={'pk': self.alice_chat.id}),
            {'title': 'Dark Mode', 'description': 'Support system theme.'},
            format='json',
        )
        self.assertEqual(post_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(post_res.data['conversation'], self.alice_chat.id)

        Requirement.objects.create(
            user=self.alice,
            conversation=self.other_chat,
            title='Markdown Editor',
        )

        get_res = self.client.get(
            reverse('conversation-requirements', kwargs={'pk': self.alice_chat.id})
        )
        self.assertEqual(get_res.status_code, status.HTTP_200_OK)
        self.assertEqual(get_res.data['count'], 1)
        self.assertEqual(get_res.data['results'][0]['title'], 'Dark Mode')

    def test_users_cannot_access_or_link_other_users_requirements(self):
        alice_req = Requirement.objects.create(
            user=self.alice,
            conversation=self.alice_chat,
            title='Private Requirement',
        )

        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.bob_token.key}')

        list_res = self.client.get(reverse('requirement-list-create'))
        self.assertEqual(list_res.status_code, status.HTTP_200_OK)
        self.assertEqual(list_res.data['count'], 0)

        self.assertEqual(
            self.client.get(
                reverse('requirement-detail', kwargs={'pk': alice_req.id})
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.patch(
                reverse('requirement-detail', kwargs={'pk': alice_req.id}),
                {'title': 'Tampered'},
                format='json',
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(
            self.client.delete(
                reverse('requirement-detail', kwargs={'pk': alice_req.id})
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )
        # Bob cannot link a requirement to Alice's conversation
        self.assertEqual(
            self.client.post(
                reverse('requirement-list-create'),
                {'conversation': str(self.alice_chat.id), 'title': 'Injected'},
                format='json',
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.post(
                reverse('conversation-requirements', kwargs={'pk': self.alice_chat.id}),
                {'title': 'Injected'},
                format='json',
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_unauthenticated_requirement_requests_rejected(self):
        self.client.credentials()
        self.assertEqual(
            self.client.get(reverse('requirement-list-create')).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )


class RequirementApprovalAndPermissionTests(APITestCase):
    def setUp(self):
        self.alice, self.alice_token = _create_user_and_token('appr_alice')
        self.bob, self.bob_token = _create_user_and_token('appr_bob')
        self.admin = User.objects.create_user(
            username='appr_admin',
            password='adminpass123',
            is_staff=True,
        )
        self.admin_token = Token.objects.create(user=self.admin)
        self.requirement = Requirement.objects.create(
            user=self.alice,
            title='Payment Gateway',
            description='Integrate Stripe checkout.',
        )

    def test_cannot_bypass_workflow_via_patch_status(self):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.alice_token.key}')
        for blocked_status in (
            Requirement.Status.PENDING,
            Requirement.Status.APPROVED,
            Requirement.Status.REJECTED,
        ):
            res = self.client.patch(
                reverse('requirement-detail', kwargs={'pk': self.requirement.id}),
                {'status': blocked_status},
                format='json',
            )
            self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_submit_reject_resubmit_and_approve_workflow(self):
        # Owner submits draft -> pending
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.alice_token.key}')
        submit_res = self.client.post(
            reverse('requirement-submit', kwargs={'pk': self.requirement.id})
        )
        self.assertEqual(submit_res.status_code, status.HTTP_200_OK)
        self.assertEqual(submit_res.data['status'], Requirement.Status.PENDING)

        # Cannot submit twice
        dup_submit_res = self.client.post(
            reverse('requirement-submit', kwargs={'pk': self.requirement.id})
        )
        self.assertEqual(dup_submit_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Non-admin users cannot approve or reject
        for token in (self.alice_token, self.bob_token):
            self.client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')
            self.assertEqual(
                self.client.post(
                    reverse('requirement-approve', kwargs={'pk': self.requirement.id})
                ).status_code,
                status.HTTP_403_FORBIDDEN,
            )
            self.assertEqual(
                self.client.post(
                    reverse('requirement-reject', kwargs={'pk': self.requirement.id}),
                    {'rejection_reason': 'Nope'},
                    format='json',
                ).status_code,
                status.HTTP_403_FORBIDDEN,
            )

        # Admin sees all requirements and filters pending queue
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.admin_token.key}')
        queue_res = self.client.get(
            reverse('requirement-list-create'),
            {'status': Requirement.Status.PENDING},
        )
        self.assertEqual(queue_res.status_code, status.HTTP_200_OK)
        self.assertEqual(queue_res.data['count'], 1)

        # Rejection requires a reason
        bad_reject_res = self.client.post(
            reverse('requirement-reject', kwargs={'pk': self.requirement.id}),
            {'rejection_reason': '   '},
            format='json',
        )
        self.assertEqual(bad_reject_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Admin rejects with reason
        reject_res = self.client.post(
            reverse('requirement-reject', kwargs={'pk': self.requirement.id}),
            {'rejection_reason': 'Please specify currency and refund policy.'},
            format='json',
        )
        self.assertEqual(reject_res.status_code, status.HTTP_200_OK)
        self.assertEqual(reject_res.data['status'], Requirement.Status.REJECTED)
        self.assertEqual(reject_res.data['approved_by'], self.admin.id)
        self.assertEqual(reject_res.data['approved_by_username'], 'appr_admin')
        self.assertIsNotNone(reject_res.data['approved_at'])
        self.assertEqual(
            reject_res.data['rejection_reason'],
            'Please specify currency and refund policy.',
        )

        # Cannot approve a rejected requirement directly
        self.assertEqual(
            self.client.post(
                reverse('requirement-approve', kwargs={'pk': self.requirement.id})
            ).status_code,
            status.HTTP_400_BAD_REQUEST,
        )

        # Owner updates and re-submits -> clears previous review info
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.alice_token.key}')
        resubmit_res = self.client.post(
            reverse('requirement-submit', kwargs={'pk': self.requirement.id})
        )
        self.assertEqual(resubmit_res.status_code, status.HTTP_200_OK)
        self.assertEqual(resubmit_res.data['status'], Requirement.Status.PENDING)
        self.assertIsNone(resubmit_res.data['approved_by'])
        self.assertIsNone(resubmit_res.data['approved_at'])
        self.assertEqual(resubmit_res.data['rejection_reason'], '')

        # Admin approves resubmitted requirement
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.admin_token.key}')
        approve_res = self.client.post(
            reverse('requirement-approve', kwargs={'pk': self.requirement.id})
        )
        self.assertEqual(approve_res.status_code, status.HTTP_200_OK)
        self.assertEqual(approve_res.data['status'], Requirement.Status.APPROVED)
        self.assertEqual(approve_res.data['approved_by'], self.admin.id)
        self.assertEqual(approve_res.data['approved_by_username'], 'appr_admin')
        self.assertIsNotNone(approve_res.data['approved_at'])
        self.assertEqual(approve_res.data['rejection_reason'], '')

    def test_other_user_cannot_submit_someone_elses_requirement(self):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.bob_token.key}')
        res = self.client.post(
            reverse('requirement-submit', kwargs={'pk': self.requirement.id})
        )
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)
