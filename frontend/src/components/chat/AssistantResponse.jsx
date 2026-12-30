import { memo, useEffect, useState, useTransition } from 'react';
import { Check, Copy, Pencil } from 'lucide-react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

const plugins = [remarkGfm];
const components = {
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

function AssistantResponse({ message }) {
  const [edit, setEdit] = useState(null);
  const [draft, setDraft] = useState(null);
  const [saving, startSaving] = useTransition();
  const [copyState, setCopyState] = useState('');
  const content = edit ?? message.content ?? '';
  const editing = draft !== null;

  useEffect(() => {
    if (copyState !== 'Copied!') return;
    const timer = setTimeout(() => setCopyState(''), 2000);
    return () => clearTimeout(timer);
  }, [copyState]);

  async function copyResponse() {
    setCopyState('Copying…');
    try {
      await navigator.clipboard.writeText(content);
      setCopyState('Copied!');
    } catch {
      setCopyState('Copy failed. Check clipboard access and try again.');
    }
  }

  function saveResponse() {
    if (!draft.trim()) return;
    startSaving(() => {
      setEdit(draft);
      setDraft(null);
    });
  }

  if (editing) {
    return (
      <div className="response-editor">
        <textarea
          aria-label="Edit response Markdown"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          disabled={saving}
          autoFocus
        />
        <small>Local only. Switching chats or refreshing discards edits.</small>
        {!draft.trim() && <div role="alert">Response cannot be empty.</div>}
        <div className="response-actions">
          <button disabled={saving || !draft.trim()} onClick={saveResponse}>
            {saving ? 'Saving…' : 'Save'}
          </button>
          <button disabled={saving} onClick={() => setDraft(null)}>Cancel</button>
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
          <button disabled={copying} onClick={() => {
            setCopyState('');
            setDraft(content);
          }}>
            <Pencil size={14} aria-hidden="true" /> Edit
          </button>
          <button disabled={copying || !content.trim()} onClick={copyResponse}>
            {copyState === 'Copied!' ? <Check size={14} /> : <Copy size={14} />}
            {copying ? copyState : 'Copy'}
          </button>
          <small role="status">{!copying && copyState}</small>
          {edit !== null && <small role="status">Saved locally for this view only</small>}
        </div>
      )}
    </>
  );
}

export default AssistantResponse;
