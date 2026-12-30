"""
Immutable requirement version storage, integrity verification, comparison, and audit helpers.
"""

import difflib
import hashlib
import json

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from .models import Conversation, Message, RequirementVersion

STORY_COMPARE_FIELDS = (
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
)


def compute_version_hash(content, structured_content):
    """Return a deterministic SHA-256 digest of a version's immutable snapshot."""
    canonical = json.dumps(
        {
            'content': content or '',
            'structured_content': structured_content or {},
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(',', ':'),
    )
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def verify_version_integrity(version):
    """Confirm the persisted version matches its recorded SHA-256 digest."""
    expected = version.content_hash or ''
    actual = compute_version_hash(version.content, version.structured_content)
    verified = bool(expected) and (expected == actual)
    return {
        'verified': verified,
        'expected_hash': expected,
        'actual_hash': actual,
    }


def _story_dict(story):
    """Convert a UserStory model instance into a canonical snapshot dict."""
    return {
        'story_code': story.story_code,
        'epic': story.epic,
        'user_story': story.user_story,
        'objective': story.objective,
        'functional_requirements': list(story.functional_requirements or []),
        'acceptance_criteria': list(story.acceptance_criteria or []),
        'dependencies': list(story.dependencies or []),
        'edge_cases': list(story.edge_cases or []),
        'negative_scenarios': list(story.negative_scenarios or []),
        'validation_requirements': list(story.validation_requirements or []),
        'assumptions': list(story.assumptions or []),
        'priority': story.priority,
        'duplicate_warnings': list(story.duplicate_warnings or []),
    }


def build_structured_snapshot(conversation, user_stories=None):
    """Build an immutable structured snapshot from a conversation and its user stories."""
    stories_qs = user_stories if user_stories is not None else conversation.user_stories.all()
    stories = [
        item if isinstance(item, dict) else _story_dict(item)
        for item in stories_qs
    ]
    return {
        'requirement_status': conversation.requirement_status,
        'requirement_summary': dict(conversation.requirement_summary or {}),
        'missing_fields': list(conversation.missing_fields or []),
        'pending_conflicts': list(conversation.pending_conflicts or []),
        'user_stories': stories,
    }


def get_latest_assistant_content(conversation):
    """Return the latest assistant message content for a conversation, or empty string."""
    content = (
        conversation.messages
        .filter(role=Message.Role.ASSISTANT)
        .order_by('-created_at', '-id')
        .values_list('content', flat=True)
        .first()
    )
    return content or ''


def create_requirement_version(
    conversation,
    user=None,
    content=None,
    structured_content=None,
    source=RequirementVersion.Source.MANUAL,
    change_note='',
):
    """
    Create a new immutable RequirementVersion inside a locked DB transaction.

    Uses select_for_update() on Conversation so concurrent requests always get
    strictly sequential version numbers without overwriting prior versions.
    Re-reads the saved record from PostgreSQL to confirm persistence & hash.
    """
    with transaction.atomic():
        locked_conversation = Conversation.objects.select_for_update().get(pk=conversation.pk)

        latest_number = (
            RequirementVersion.objects
            .filter(conversation=locked_conversation)
            .aggregate(max_num=Max('version_number'))['max_num']
            or 0
        )
        next_number = latest_number + 1

        snapshot_content = (
            content.replace('\r\n', '\n').replace('\r', '\n')
            if content is not None
            else get_latest_assistant_content(locked_conversation)
        )
        snapshot_structured = (
            dict(structured_content)
            if structured_content is not None
            else build_structured_snapshot(locked_conversation)
        )
        content_hash = compute_version_hash(snapshot_content, snapshot_structured)

        # Mark prior active version(s) superseded without touching their snapshot content.
        RequirementVersion.objects.filter(
            conversation=locked_conversation,
            status=RequirementVersion.Status.ACTIVE,
        ).update(status=RequirementVersion.Status.SUPERSEDED)

        created = RequirementVersion.objects.create(
            conversation=locked_conversation,
            version_number=next_number,
            content=snapshot_content,
            structured_content=snapshot_structured,
            status=RequirementVersion.Status.ACTIVE,
            source=source,
            change_note=(change_note or '')[:500],
            content_hash=content_hash,
            created_by=user if user is not None else locked_conversation.user,
        )

        # Confirm persistence directly from PostgreSQL before reporting success.
        persisted = RequirementVersion.objects.get(pk=created.pk)
        if persisted.version_number != next_number or not verify_version_integrity(persisted)['verified']:
            raise RuntimeError('Database verification failed for newly created requirement version.')

        return persisted


def _canonical_key(item):
    if isinstance(item, (dict, list)):
        return json.dumps(item, sort_keys=True, ensure_ascii=False)
    return str(item)


def _diff_list(old_items, new_items):
    """Return (added, removed, unchanged) preserving original order and object values."""
    old_map = {_canonical_key(item): item for item in (old_items or [])}
    new_map = {_canonical_key(item): item for item in (new_items or [])}

    added = [val for key, val in new_map.items() if key not in old_map]
    removed = [val for key, val in old_map.items() if key not in new_map]
    unchanged = [val for key, val in new_map.items() if key in old_map]
    return added, removed, unchanged


def _index_stories(structured_content):
    stories = (structured_content or {}).get('user_stories') or []
    indexed = {}
    for story in stories:
        if isinstance(story, dict) and story.get('story_code'):
            indexed[str(story['story_code'])] = story
    return indexed


def _diff_summary_fields(old_summary, new_summary):
    added = {}
    modified = {}
    deleted = {}
    unchanged = {}

    old_dict = old_summary or {}
    new_dict = new_summary or {}

    for key in sorted(set(old_dict.keys()) | set(new_dict.keys())):
        if key not in old_dict:
            added[key] = new_dict[key]
        elif key not in new_dict:
            deleted[key] = old_dict[key]
        elif old_dict[key] != new_dict[key]:
            modified[key] = {'from': old_dict[key], 'to': new_dict[key]}
        else:
            unchanged[key] = new_dict[key]

    return added, modified, deleted, unchanged


def compare_requirement_versions(old_version, new_version):
    """
    Compare two RequirementVersion snapshots and generate a structured audit report.
    """
    old_check = verify_version_integrity(old_version)
    new_check = verify_version_integrity(new_version)
    all_verified = old_check['verified'] and new_check['verified']

    old_structured = old_version.structured_content or {}
    new_structured = new_version.structured_content or {}

    old_stories = _index_stories(old_structured)
    new_stories = _index_stories(new_structured)

    added_stories = []
    deleted_stories = []
    modified_stories = []
    unchanged_stories = []

    added_fr, modified_fr, deleted_fr = {}, {}, {}
    added_ac, modified_ac, deleted_ac = {}, {}, {}
    added_deps, modified_deps, deleted_deps = {}, {}, {}
    added_assump, modified_assump, deleted_assump = {}, {}, {}
    priority_changes = {}

    for code in sorted(set(old_stories.keys()) | set(new_stories.keys())):
        if code not in old_stories:
            story = new_stories[code]
            added_stories.append(story)
            if story.get('functional_requirements'):
                added_fr[code] = list(story['functional_requirements'])
            if story.get('acceptance_criteria'):
                added_ac[code] = list(story['acceptance_criteria'])
            if story.get('dependencies'):
                added_deps[code] = list(story['dependencies'])
            if story.get('assumptions'):
                added_assump[code] = list(story['assumptions'])
            continue

        if code not in new_stories:
            story = old_stories[code]
            deleted_stories.append(story)
            if story.get('functional_requirements'):
                deleted_fr[code] = list(story['functional_requirements'])
            if story.get('acceptance_criteria'):
                deleted_ac[code] = list(story['acceptance_criteria'])
            if story.get('dependencies'):
                deleted_deps[code] = list(story['dependencies'])
            if story.get('assumptions'):
                deleted_assump[code] = list(story['assumptions'])
            continue

        old_story = old_stories[code]
        new_story = new_stories[code]
        changed_fields = []
        before = {}
        after = {}

        for field in STORY_COMPARE_FIELDS:
            old_val = old_story.get(field)
            new_val = new_story.get(field)
            if _canonical_key(old_val) != _canonical_key(new_val):
                changed_fields.append(field)
                before[field] = old_val
                after[field] = new_val

        if not changed_fields:
            unchanged_stories.append(new_story)
            continue

        modified_stories.append({
            'story_code': code,
            'changed_fields': changed_fields,
            'before': before,
            'after': after,
        })

        for field_name, add_map, mod_map, del_map in (
            ('functional_requirements', added_fr, modified_fr, deleted_fr),
            ('acceptance_criteria', added_ac, modified_ac, deleted_ac),
            ('dependencies', added_deps, modified_deps, deleted_deps),
            ('assumptions', added_assump, modified_assump, deleted_assump),
        ):
            if field_name in changed_fields:
                added, removed, _ = _diff_list(before[field_name], after[field_name])
                mod_map[code] = {'added': added, 'removed': removed}
                if added:
                    add_map[code] = added
                if removed:
                    del_map[code] = removed

        if 'priority' in changed_fields:
            priority_changes[code] = {
                'from': before['priority'],
                'to': after['priority'],
            }

    added_summary, modified_summary, deleted_summary, unchanged_summary = _diff_summary_fields(
        old_structured.get('requirement_summary'),
        new_structured.get('requirement_summary'),
    )

    content_changed = (old_version.content or '') != (new_version.content or '')
    content_diff = []
    if content_changed:
        content_diff = list(difflib.unified_diff(
            (old_version.content or '').splitlines(),
            (new_version.content or '').splitlines(),
            fromfile=f'v{old_version.version_number}',
            tofile=f'v{new_version.version_number}',
            lineterm='',
        ))

    return {
        'project_id': str(new_version.conversation_id),
        'previous_version_id': str(old_version.id),
        'new_version_id': str(new_version.id),
        'previous_version_number': old_version.version_number,
        'new_version_number': new_version.version_number,
        'created_at': new_version.created_at.isoformat(),
        'comparison_generated_at': timezone.now().isoformat(),
        'verification_status': 'verified' if all_verified else 'integrity_error',
        'content_changed': content_changed,
        'added_content': {
            'user_stories': added_stories,
            'functional_requirements': added_fr,
            'acceptance_criteria': added_ac,
            'dependencies': added_deps,
            'assumptions': added_assump,
            'summary_fields': added_summary,
        },
        'modified_content': {
            'user_stories': modified_stories,
            'functional_requirements': modified_fr,
            'acceptance_criteria': modified_ac,
            'dependencies': modified_deps,
            'assumptions': modified_assump,
            'priorities': priority_changes,
            'summary_fields': modified_summary,
            'content_diff': content_diff,
        },
        'deleted_content': {
            'user_stories': deleted_stories,
            'functional_requirements': deleted_fr,
            'acceptance_criteria': deleted_ac,
            'dependencies': deleted_deps,
            'assumptions': deleted_assump,
            'summary_fields': deleted_summary,
        },
        'unchanged_content': {
            'user_stories': unchanged_stories,
            'summary_fields': unchanged_summary,
            'content_unchanged': not content_changed,
        },
        'audit': {
            'added_stories_count': len(added_stories),
            'modified_stories_count': len(modified_stories),
            'deleted_stories_count': len(deleted_stories),
            'unchanged_stories_count': len(unchanged_stories),
            'previous_version_verified': old_check['verified'],
            'new_version_verified': new_check['verified'],
        },
    }
