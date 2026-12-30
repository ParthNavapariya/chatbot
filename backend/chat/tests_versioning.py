"""
Comprehensive backend tests for the Requirement Version Management System.
Covers creation, retrieval, comparison, audit reports, immutability,
concurrency safety, invalid IDs, and DB persistence / edit-refine hooks.
"""

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection
from django.test import TransactionTestCase, override_settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from .models import Conversation, Message, RequirementVersion, UserStory
from .versioning import create_requirement_version, verify_version_integrity

User = get_user_model()


def _make_story(code, epic='Auth', objective='User login', fr=None, ac=None, deps=None, assumptions=None, priority='high'):
    return {
        'story_code': code,
        'epic': epic,
        'user_story': f'As a user, I want {objective.lower()}, so that I can use the app.',
        'objective': objective,
        'functional_requirements': fr or ['Allow login with email and password'],
        'acceptance_criteria': ac or [
            {'scenario': 'Valid login', 'given': 'registered user', 'when': 'logs in', 'then': 'token issued'},
        ],
        'dependencies': deps or [],
        'edge_cases': [],
        'negative_scenarios': [],
        'validation_requirements': [],
        'assumptions': assumptions or ['Email must be unique'],
        'priority': priority,
        'duplicate_warnings': [],
    }


class RequirementVersionManagementTests(TransactionTestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex[:8]
        self.user_a = User.objects.create_user(username=f'ver_a_{suffix}', password='Password123!')
        self.user_b = User.objects.create_user(username=f'ver_b_{suffix}', password='Password123!')
        self.token_a, _ = Token.objects.get_or_create(user=self.user_a)
        self.token_b, _ = Token.objects.get_or_create(user=self.user_b)

        self.anon = APIClient()
        self.client_a = APIClient()
        self.client_a.credentials(HTTP_AUTHORIZATION=f'Token {self.token_a.key}')
        self.client_b = APIClient()
        self.client_b.credentials(HTTP_AUTHORIZATION=f'Token {self.token_b.key}')

        self.conversation = Conversation.objects.create(
            user=self.user_a,
            title='DeepScrum Project',
            requirement_summary={'platform': 'web', 'auth': 'token'},
        )
        self.other_conversation = Conversation.objects.create(
            user=self.user_a,
            title='Other Project',
        )
        self.versions_url = f'/api/chat/conversations/{self.conversation.id}/versions/'
        self.compare_url = f'{self.versions_url}compare/'

    def test_create_first_version_and_persist_in_db(self):
        payload = {
            'content': '## Project Overview\n\nInitial v1 requirements.',
            'structured_content': {
                'requirement_summary': {'platform': 'web'},
                'user_stories': [_make_story('US-01')],
            },
            'change_note': 'Initial version',
        }
        resp = self.client_a.post(self.versions_url, payload, format='json', HTTP_HOST='localhost')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['project_id'], str(self.conversation.id))
        self.assertEqual(resp.data['version_number'], 1)
        self.assertEqual(resp.data['status'], 'active')
        self.assertEqual(resp.data['verification_status'], 'verified')
        self.assertTrue(resp.data['content_hash'])

        db_version = RequirementVersion.objects.get(id=resp.data['id'])
        self.assertEqual(db_version.conversation_id, self.conversation.id)
        self.assertEqual(db_version.version_number, 1)
        self.assertEqual(db_version.content, payload['content'])
        self.assertTrue(verify_version_integrity(db_version)['verified'])

    def test_create_subsequent_versions_preserves_previous(self):
        v1 = self.client_a.post(
            self.versions_url,
            {'content': 'Version 1 content', 'change_note': 'v1'},
            format='json',
            HTTP_HOST='localhost',
        ).data
        v2 = self.client_a.post(
            self.versions_url,
            {'content': 'Version 2 content', 'change_note': 'v2'},
            format='json',
            HTTP_HOST='localhost',
        ).data
        v3 = self.client_a.post(
            self.versions_url,
            {'content': 'Version 3 content', 'change_note': 'v3'},
            format='json',
            HTTP_HOST='localhost',
        ).data

        self.assertEqual([v1['version_number'], v2['version_number'], v3['version_number']], [1, 2, 3])

        db_v1 = RequirementVersion.objects.get(id=v1['id'])
        db_v2 = RequirementVersion.objects.get(id=v2['id'])
        db_v3 = RequirementVersion.objects.get(id=v3['id'])

        self.assertEqual(db_v1.status, RequirementVersion.Status.SUPERSEDED)
        self.assertEqual(db_v2.status, RequirementVersion.Status.SUPERSEDED)
        self.assertEqual(db_v3.status, RequirementVersion.Status.ACTIVE)
        self.assertEqual(db_v1.content, 'Version 1 content')
        self.assertEqual(db_v2.content, 'Version 2 content')
        self.assertEqual(db_v3.content, 'Version 3 content')

    def test_retrieve_historical_versions_and_enforce_privacy(self):
        r1 = self.client_a.post(self.versions_url, {'content': 'First'}, format='json', HTTP_HOST='localhost')
        r2 = self.client_a.post(self.versions_url, {'content': 'Second'}, format='json', HTTP_HOST='localhost')
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 201)

        list_resp = self.client_a.get(self.versions_url, HTTP_HOST='localhost')
        self.assertEqual(list_resp.status_code, 200)
        self.assertEqual(list_resp.data['count'], 2)
        self.assertEqual([v['version_number'] for v in list_resp.data['versions']], [2, 1])

        detail_resp = self.client_a.get(f"{self.versions_url}{r1.data['id']}/", HTTP_HOST='localhost')
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.data['content'], 'First')
        self.assertEqual(detail_resp.data['status'], 'superseded')

        # Unauthenticated & cross-user protection
        self.assertEqual(self.anon.get(self.versions_url, HTTP_HOST='localhost').status_code, 401)
        self.assertEqual(self.client_b.get(self.versions_url, HTTP_HOST='localhost').status_code, 404)
        self.assertEqual(self.client_b.get(f"{self.versions_url}{r1.data['id']}/", HTTP_HOST='localhost').status_code, 404)

    def test_compare_two_versions_and_audit_report(self):
        story_unchanged = _make_story('US-01', epic='Core', objective='View dashboard', priority='medium')
        story_mod_old = _make_story(
            'US-02',
            epic='Auth',
            objective='User login',
            fr=['Email login'],
            ac=[{'scenario': 'Login ok', 'given': 'user', 'when': 'logs in', 'then': 'dashboard'}],
            deps=[],
            assumptions=['Single role'],
            priority='medium',
        )
        story_mod_new = _make_story(
            'US-02',
            epic='Auth',
            objective='User login with lockout',
            fr=['Email login', 'Lock account after 5 failed attempts'],
            ac=[
                {'scenario': 'Login ok', 'given': 'user', 'when': 'logs in', 'then': 'dashboard'},
                {'scenario': 'Lockout', 'given': '5 failures', 'when': '6th try', 'then': 'locked'},
            ],
            deps=['US-01'],
            assumptions=['Single role', '15 min lockout'],
            priority='high',
        )
        story_deleted = _make_story('US-03', epic='Legacy', objective='Export CSV')
        story_added = _make_story('US-04', epic='Alerts', objective='Email alerts', priority='low')

        v1 = self.client_a.post(
            self.versions_url,
            {
                'content': 'Line 1\nLine 2',
                'structured_content': {
                    'requirement_summary': {'platform': 'web', 'legacy': True},
                    'user_stories': [story_unchanged, story_mod_old, story_deleted],
                },
            },
            format='json',
            HTTP_HOST='localhost',
        ).data

        v2 = self.client_a.post(
            self.versions_url,
            {
                'content': 'Line 1\nLine 2 updated\nLine 3',
                'structured_content': {
                    'requirement_summary': {'platform': 'web', 'hosting': 'VPS'},
                    'user_stories': [story_unchanged, story_mod_new, story_added],
                },
            },
            format='json',
            HTTP_HOST='localhost',
        ).data

        # Compare by UUID and by version number — both must produce identical structured diffs.
        for query in (f"?from={v1['id']}&to={v2['id']}", '?from=1&to=2'):
            cmp_resp = self.client_a.get(f'{self.compare_url}{query}', HTTP_HOST='localhost')
            self.assertEqual(cmp_resp.status_code, 200, cmp_resp.data)
            report = cmp_resp.data

            self.assertEqual(report['previous_version_number'], 1)
            self.assertEqual(report['new_version_number'], 2)
            self.assertEqual(report['verification_status'], 'verified')
            self.assertTrue(report['content_changed'])
            self.assertIn('created_at', report)

            self.assertEqual([s['story_code'] for s in report['added_content']['user_stories']], ['US-04'])
            self.assertEqual([s['story_code'] for s in report['deleted_content']['user_stories']], ['US-03'])
            self.assertEqual([s['story_code'] for s in report['unchanged_content']['user_stories']], ['US-01'])
            self.assertEqual([s['story_code'] for s in report['modified_content']['user_stories']], ['US-02'])

            self.assertIn('Lock account after 5 failed attempts', report['modified_content']['functional_requirements']['US-02']['added'])
            self.assertEqual(len(report['modified_content']['acceptance_criteria']['US-02']['added']), 1)
            self.assertEqual(report['modified_content']['dependencies']['US-02']['added'], ['US-01'])
            self.assertEqual(report['modified_content']['assumptions']['US-02']['added'], ['15 min lockout'])
            self.assertEqual(report['modified_content']['priorities']['US-02'], {'from': 'medium', 'to': 'high'})
            self.assertEqual(report['added_content']['summary_fields'], {'hosting': 'VPS'})
            self.assertEqual(report['deleted_content']['summary_fields'], {'legacy': True})
            self.assertEqual(report['unchanged_content']['summary_fields'], {'platform': 'web'})
            self.assertEqual(report['audit']['added_stories_count'], 1)
            self.assertEqual(report['audit']['modified_stories_count'], 1)
            self.assertEqual(report['audit']['deleted_stories_count'], 1)
            self.assertEqual(report['audit']['unchanged_stories_count'], 1)

    def test_previous_version_immutability_and_tamper_detection(self):
        created = self.client_a.post(
            self.versions_url,
            {'content': 'Immutable v1'},
            format='json',
            HTTP_HOST='localhost',
        ).data
        version = RequirementVersion.objects.get(id=created['id'])
        detail_url = f"{self.versions_url}{version.id}/"

        # HTTP layer blocks PUT, PATCH, DELETE
        self.assertEqual(self.client_a.put(detail_url, {'content': 'hack'}, format='json', HTTP_HOST='localhost').status_code, 405)
        self.assertEqual(self.client_a.patch(detail_url, {'content': 'hack'}, format='json', HTTP_HOST='localhost').status_code, 405)
        self.assertEqual(self.client_a.delete(detail_url, HTTP_HOST='localhost').status_code, 405)

        # Model layer blocks save() and delete()
        version.content = 'Tampered'
        with self.assertRaises(ValidationError):
            version.save()
        with self.assertRaises(ValidationError):
            version.delete()

        # QuerySet layer blocks bulk update of content, invalid status reset, and delete()
        with self.assertRaises(ValidationError):
            RequirementVersion.objects.filter(id=version.id).update(content='Tampered')
        with self.assertRaises(ValidationError):
            RequirementVersion.objects.filter(id=version.id).update(status=RequirementVersion.Status.ACTIVE)
        with self.assertRaises(ValidationError):
            RequirementVersion.objects.filter(id=version.id).delete()

        # Raw SQL tampering is detected by SHA-256 verification
        with connection.cursor() as cursor:
            cursor.execute(
                'UPDATE chat_requirementversion SET content = %s WHERE id = %s',
                ['Tampered via SQL', str(version.id)],
            )
        tampered = RequirementVersion.objects.get(id=version.id)
        self.assertFalse(verify_version_integrity(tampered)['verified'])
        tampered_resp = self.client_a.get(detail_url, HTTP_HOST='localhost')
        self.assertEqual(tampered_resp.data['verification_status'], 'integrity_error')

    def test_concurrent_version_creation(self):
        worker_count = 6
        barrier = threading.Barrier(worker_count)

        def create_one(idx):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                v = create_requirement_version(
                    conversation=self.conversation,
                    user=self.user_a,
                    content=f'Concurrent snapshot {idx}',
                    structured_content={'worker': idx},
                    change_note=f'worker-{idx}',
                )
                return v.version_number
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            numbers = sorted(pool.map(create_one, range(worker_count)))

        self.assertEqual(numbers, list(range(1, worker_count + 1)))
        versions = list(RequirementVersion.objects.filter(conversation=self.conversation).order_by('version_number'))
        self.assertEqual(len(versions), worker_count)
        self.assertEqual([v.status for v in versions[:-1]], ['superseded'] * (worker_count - 1))
        self.assertEqual(versions[-1].status, 'active')

    def test_invalid_version_ids_and_cross_project_compare(self):
        v1 = self.client_a.post(self.versions_url, {'content': 'v1'}, format='json', HTTP_HOST='localhost').data
        other_url = f'/api/chat/conversations/{self.other_conversation.id}/versions/'
        other_v1 = self.client_a.post(other_url, {'content': 'other v1'}, format='json', HTTP_HOST='localhost').data

        # Detail endpoint invalid/missing/cross-project UUID
        self.assertEqual(self.client_a.get(f'{self.versions_url}not-a-uuid/', HTTP_HOST='localhost').status_code, 404)
        self.assertEqual(self.client_a.get(f'{self.versions_url}{uuid.uuid4()}/', HTTP_HOST='localhost').status_code, 404)
        self.assertEqual(self.client_a.get(f"{self.versions_url}{other_v1['id']}/", HTTP_HOST='localhost').status_code, 404)

        # Compare endpoint invalid params & cross-project IDs
        self.assertEqual(self.client_a.get(self.compare_url, HTTP_HOST='localhost').status_code, 400)
        self.assertEqual(self.client_a.get(f"{self.compare_url}?from={v1['id']}", HTTP_HOST='localhost').status_code, 400)
        self.assertEqual(self.client_a.get(f'{self.compare_url}?from=bad&to=1', HTTP_HOST='localhost').status_code, 400)
        self.assertEqual(self.client_a.get(f'{self.compare_url}?from=0&to=1', HTTP_HOST='localhost').status_code, 400)
        self.assertEqual(self.client_a.get(f'{self.compare_url}?from=1&to=99', HTTP_HOST='localhost').status_code, 404)
        self.assertEqual(
            self.client_a.get(f"{self.compare_url}?from={v1['id']}&to={other_v1['id']}", HTTP_HOST='localhost').status_code,
            404,
        )

    @override_settings(AI_PROVIDER='echo')
    def test_edit_message_and_story_refinement_create_versions(self):
        msg = Message.objects.create(
            conversation=self.conversation,
            role=Message.Role.ASSISTANT,
            content='## Overview\n\nOriginal requirement.',
        )
        # First message edit creates baseline v1 + edited v2
        edit_resp = self.client_a.patch(
            f'/api/chat/conversations/{self.conversation.id}/messages/{msg.id}/',
            {'content': '## Overview\n\nEdited requirement.'},
            format='json',
            HTTP_HOST='localhost',
        )
        self.assertEqual(edit_resp.status_code, 200)
        self.assertEqual(RequirementVersion.objects.filter(conversation=self.conversation).count(), 2)

        # Generate story -> creates v3
        gen_resp = self.client_a.post(
            f'/api/chat/conversations/{self.conversation.id}/stories/',
            {'requirements': 'Allow user profile update'},
            format='json',
            HTTP_HOST='localhost',
        )
        self.assertEqual(gen_resp.status_code, 201)
        story_id = gen_resp.data['stories'][0]['id']
        self.assertEqual(RequirementVersion.objects.filter(conversation=self.conversation).count(), 3)

        # Refine story -> creates v4
        ref_resp = self.client_a.post(
            f'/api/chat/conversations/{self.conversation.id}/stories/{story_id}/refine/',
            {'feedback': 'Add avatar upload validation'},
            format='json',
            HTTP_HOST='localhost',
        )
        self.assertEqual(ref_resp.status_code, 200)
        self.assertEqual(RequirementVersion.objects.filter(conversation=self.conversation).count(), 4)

        # Verify compare v3 vs v4 shows US-01 modified cleanly
        cmp_resp = self.client_a.get(f'{self.compare_url}?from=3&to=4', HTTP_HOST='localhost')
        self.assertEqual(cmp_resp.status_code, 200)
        self.assertEqual(cmp_resp.data['verification_status'], 'verified')
        self.assertEqual(cmp_resp.data['audit']['modified_stories_count'], 1)
