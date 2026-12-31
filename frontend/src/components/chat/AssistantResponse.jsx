import { memo, useEffect, useState } from 'react';
import { Check, Copy, Pencil } from 'lucide-react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

import MermaidDiagram from './MermaidDiagram';

const plugins = [remarkGfm];
const components = {
  pre: ({ children }) => {
    if (children?.props?.className === 'language-mermaid') {
      return <MermaidDiagram source={children.props.children} />;
    }
    return <pre>{children}</pre>;
  },
  table: ({ children }) => (
    <div className="response-table" tabIndex={0}>
      <table>{children}</table>
    </div>
  ),
  // Keep remote images from loading automatically in generated replies.
  img: ({ alt, src }) => <a href={src}>{alt || 'Image'}</a>,
};

const ResponseBody = memo(function ResponseBody({ content }) {
  return (
    <div className="response-body">
      <Markdown remarkPlugins={plugins} components={components}>
        {content}
      </Markdown>
    </div>
  );
});

function AssistantResponse({ message, onEditMessage }) {
  const [draft, setDraft] = useState(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [saveState, setSaveState] = useState('');
  const [copyState, setCopyState] = useState('');
  const content = message.content ?? '';
  const editing = draft !== null;

  useEffect(() => {
    if (copyState !== 'Copied!') return;
    const timer = setTimeout(() => setCopyState(''), 2000);
    return () => clearTimeout(timer);
  }, [copyState]);

  useEffect(() => {
    if (saveState !== 'Saved') return;
    const timer = setTimeout(() => setSaveState(''), 2000);
    return () => clearTimeout(timer);
  }, [saveState]);

  async function copyResponse() {
    setCopyState('Copying…');
    try {
      await navigator.clipboard.writeText(content);
      setCopyState('Copied!');
    } catch {
      setCopyState('Copy failed. Check clipboard access and try again.');
    }
  }

  async function saveResponse() {
    if (!draft.trim() || saving) return;
    setSaving(true);
    setSaveError('');
    try {
      await onEditMessage(message.id, draft);
      setDraft(null);
      setSaveState('Saved');
    } catch (requestError) {
      setSaveError(requestError.message || 'Unable to save changes. Please try again.');
    } finally {
      setSaving(false);
    }
  }

  if (editing) {
    return (
      <div className="response-editor">
        <textarea
          aria-label="Edit response Markdown"
          value={draft}
          onChange={(event) => {
            setDraft(event.target.value);
            if (saveError) setSaveError('');
          }}
          disabled={saving}
          autoFocus
        />
        {!draft.trim() && <div role="alert">Response cannot be empty.</div>}
        {saveError && <div role="alert">{saveError}</div>}
        <div className="response-actions">
          <button disabled={saving || !draft.trim()} onClick={saveResponse}>
            {saving ? 'Saving…' : 'Save'}
          </button>
          <button
            disabled={saving}
            onClick={() => {
              setSaveError('');
              setDraft(null);
            }}
          >
            Cancel
          </button>
        </div>
      </div>
    );
  }

  const copying = copyState === 'Copying…';
  return (
    <>
      {content.trim() ? <ResponseBody content={content} /> :
        !message.isStreaming && <small>No response received.</small>}
      {message.isStreaming && <span className="streaming-cursor" aria-hidden="true" />}
      {!message.isStreaming && message.id !== 'welcome' && (
        <div className="response-actions">
          <button disabled={copying || !onEditMessage} onClick={() => {
            setCopyState('');
            setSaveState('');
            setSaveError('');
            setDraft(content);
          }}>
            <Pencil size={14} aria-hidden="true" /> Edit
          </button>
          <button disabled={copying || !content.trim()} onClick={copyResponse}>
            {copyState === 'Copied!' ? <Check size={14} /> : <Copy size={14} />}
            {copying ? copyState : 'Copy'}
          </button>
          <small role="status">{!copying && (copyState || saveState)}</small>
        </div>
      )}
    </>
  );
}

export default AssistantResponse;
