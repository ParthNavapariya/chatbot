import { useState } from 'react';
import {
  AlertTriangle,
  CircleAlert,
  History,
  ListChecks,
  RefreshCw,
  Sparkles,
  X,
} from 'lucide-react';

function BulletSection({ title, items }) {
  if (!Array.isArray(items) || items.length === 0) return null;
  return (
    <div className="story-section">
      <h3>{title}</h3>
      <ul className="story-list">
        {items.map((item, idx) => (
          <li key={`${title}-${idx}`}>{item}</li>
        ))}
      </ul>
    </div>
  );
}

function formatDateTime(value) {
  if (!value) return '';
  try {
    return new Date(value).toLocaleString();
  } catch {
    return value;
  }
}

function StoryCard({ story, isRefining, onRefine, defaultOpen }) {
  const [feedback, setFeedback] = useState('');
  const [localError, setLocalError] = useState('');

  async function handleSubmitRefine(event) {
    event.preventDefault();
    const trimmed = feedback.trim();
    if (!trimmed || isRefining) return;

    setLocalError('');
    try {
      await onRefine(story.id, trimmed);
      setFeedback('');
    } catch (requestError) {
      setLocalError(requestError.message || 'Unable to refine this story.');
    }
  }

  const priority = (story.priority || 'medium').toLowerCase();
  const criteria = Array.isArray(story.acceptance_criteria) ? story.acceptance_criteria : [];
  const history = Array.isArray(story.refinement_history) ? story.refinement_history : [];

  return (
    <details className="story-card" open={defaultOpen}>
      <summary className="story-summary">
        <span className="story-summary-main">
          <span className="story-code">{story.story_code}</span>
          <span className="story-epic">{story.epic}</span>
        </span>
        <span className="story-badges">
          <span className={`priority-badge priority-${priority}`}>{priority}</span>
          <span className="version-badge">v{story.version || 1}</span>
        </span>
      </summary>

      <div className="story-body">
        <div className="story-section">
          <h3>User Story</h3>
          <p>{story.user_story}</p>
        </div>

        <div className="story-section">
          <h3>Objective</h3>
          <p>{story.objective}</p>
        </div>

        <BulletSection title="Functional Requirements" items={story.functional_requirements} />

        {criteria.length > 0 && (
          <div className="story-section">
            <h3>Acceptance Criteria</h3>
            <div className="ac-list">
              {criteria.map((criterion, idx) => (
                <div key={`${story.id}-ac-${idx}`} className="ac-card">
                  <div className="ac-scenario">{criterion.scenario || `Scenario ${idx + 1}`}</div>
                  <p><strong>Given</strong> {criterion.given}</p>
                  <p><strong>When</strong> {criterion.when}</p>
                  <p><strong>Then</strong> {criterion.then}</p>
                </div>
              ))}
            </div>
          </div>
        )}

        <BulletSection title="Dependencies" items={story.dependencies} />
        <BulletSection title="Validation Requirements" items={story.validation_requirements} />
        <BulletSection title="Edge Cases" items={story.edge_cases} />
        <BulletSection title="Negative Scenarios" items={story.negative_scenarios} />
        <BulletSection title="Assumptions" items={story.assumptions} />

        {Array.isArray(story.duplicate_warnings) && story.duplicate_warnings.length > 0 && (
          <div className="story-warning" role="note">
            <AlertTriangle size={14} aria-hidden="true" />
            <div>
              {story.duplicate_warnings.map((warning, idx) => (
                <p key={`${story.id}-warn-${idx}`}>{warning}</p>
              ))}
            </div>
          </div>
        )}

        <form className="refine-form" onSubmit={handleSubmitRefine}>
          <label className="refine-label" htmlFor={`refine-${story.id}`}>
            Refine with stakeholder feedback
          </label>
          <textarea
            id={`refine-${story.id}`}
            value={feedback}
            onChange={(event) => {
              setFeedback(event.target.value);
              if (localError) setLocalError('');
            }}
            placeholder="e.g., Add account lockout after 5 failed attempts"
            rows={2}
            disabled={isRefining}
          />
          {localError && (
            <p className="inline-error" role="alert">{localError}</p>
          )}
          <button
            type="submit"
            className="primary-button small"
            disabled={isRefining || !feedback.trim()}
          >
            <RefreshCw size={14} aria-hidden="true" />
            <span>{isRefining ? 'Refining…' : 'Refine Story'}</span>
          </button>
        </form>

        {history.length > 0 && (
          <details className="story-history">
            <summary className="story-history-summary">
              <History size={14} aria-hidden="true" />
              <span>Refinement History ({history.length})</span>
            </summary>
            <ol className="history-list">
              {[...history].reverse().map((entry, idx) => (
                <li key={`${story.id}-hist-${idx}`} className="history-item">
                  <div className="history-meta">
                    <strong>From v{entry.version}</strong>
                    {entry.refined_at && <span>{formatDateTime(entry.refined_at)}</span>}
                  </div>
                  <p className="history-feedback"><strong>Feedback:</strong> {entry.feedback}</p>
                  {entry.previous_story?.objective && (
                    <p className="history-prev">
                      <strong>Previous objective:</strong> {entry.previous_story.objective}
                    </p>
                  )}
                </li>
              ))}
            </ol>
          </details>
        )}
      </div>
    </details>
  );
}

function UserStoriesPanel({
  isOpen,
  stories,
  duplicateWarnings,
  isLoading,
  isGenerating,
  refiningStoryId,
  error,
  hasActiveConversation,
  onClose,
  onGenerate,
  onRefine,
}) {
  const [requirementsInput, setRequirementsInput] = useState('');

  if (!isOpen) return null;

  async function handleGenerateSubmit(event) {
    event.preventDefault();
    if (!hasActiveConversation || isGenerating) return;
    try {
      await onGenerate(requirementsInput);
      setRequirementsInput('');
    } catch {
      // Error is displayed via panel error banner.
    }
  }

  return (
    <>
      <div className="stories-backdrop" onClick={onClose} aria-hidden="true" />
      <aside className="stories-panel" aria-label="User Stories and Acceptance Criteria">
        <div className="stories-header">
          <div className="stories-title">
            <ListChecks size={18} aria-hidden="true" />
            <h2>User Stories ({stories.length})</h2>
          </div>
          <button
            type="button"
            className="icon-button"
            onClick={onClose}
            aria-label="Close User Stories panel"
          >
            <X size={18} aria-hidden="true" />
          </button>
        </div>

        <form className="stories-generate-form" onSubmit={handleGenerateSubmit}>
          <label className="refine-label" htmlFor="requirements-input">
            Generate from chat or custom requirements
          </label>
          <textarea
            id="requirements-input"
            value={requirementsInput}
            onChange={(event) => setRequirementsInput(event.target.value)}
            placeholder="Optional: paste business requirements (leave blank to use this conversation)"
            rows={3}
            disabled={isGenerating || !hasActiveConversation}
          />
          <button
            type="submit"
            className="primary-button small"
            disabled={isGenerating || !hasActiveConversation}
          >
            <Sparkles size={15} aria-hidden="true" />
            <span>{isGenerating ? 'Generating Stories…' : 'Generate Stories'}</span>
          </button>
        </form>

        {error && (
          <div className="chat-error compact" role="alert">
            <CircleAlert size={15} aria-hidden="true" />
            <p>{error}</p>
          </div>
        )}

        {Array.isArray(duplicateWarnings) && duplicateWarnings.length > 0 && (
          <div className="stories-overlap-banner" role="note">
            <AlertTriangle size={15} aria-hidden="true" />
            <div>
              <strong>Potential duplicate / overlapping stories detected</strong>
              {duplicateWarnings.map((item, idx) => (
                <p key={`overlap-${idx}`}>
                  {Array.isArray(item.story_codes) && item.story_codes.length > 0
                    ? `${item.story_codes.join(', ')}: `
                    : ''}
                  {item.reason}
                </p>
              ))}
            </div>
          </div>
        )}

        <div className="stories-list">
          {isLoading ? (
            <p className="loading-history">Loading user stories...</p>
          ) : stories.length === 0 ? (
            <p className="sidebar-empty">
              No user stories generated yet. Click <strong>Generate Stories</strong> above to convert requirements into structured stories and Given-When-Then acceptance criteria.
            </p>
          ) : (
            <section className="stories-accordion" aria-label="Generated stories">
              {stories.map((story, idx) => (
                <StoryCard
                  key={story.id}
                  story={story}
                  isRefining={refiningStoryId === story.id}
                  onRefine={onRefine}
                  defaultOpen={idx === 0}
                />
              ))}
            </section>
          )}
        </div>
      </aside>
    </>
  );
}

export default UserStoriesPanel;
