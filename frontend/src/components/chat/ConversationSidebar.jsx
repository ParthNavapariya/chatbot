import { useState } from 'react';
import { Check, MessageSquare, Pencil, Plus, Trash2, X } from 'lucide-react';

function ConversationSidebar({
  conversations,
  activeConversationId,
  generatingChatIds = [],
  isLoading,
  isOpen,
  onClose,
  onNewChat,
  onSelect,
  onRename,
  onDelete,
}) {
  const [editingId, setEditingId] = useState(null);
  const [draftTitle, setDraftTitle] = useState('');

  function startEdit(conversation, event) {
    event.stopPropagation();
    setEditingId(conversation.id);
    setDraftTitle(conversation.title);
  }

  function cancelEdit(event) {
    if (event) event.stopPropagation();
    setEditingId(null);
    setDraftTitle('');
  }

  async function saveEdit(conversationId, event) {
    event.preventDefault();
    event.stopPropagation();
    if (!draftTitle.trim()) return;
    await onRename(conversationId, draftTitle);
    setEditingId(null);
    setDraftTitle('');
  }

  return (
    <aside
      className={`sidebar ${isOpen ? 'sidebar-open' : ''}`}
      aria-label="Conversation history"
    >
      <div className="sidebar-header">
        <button type="button" className="new-chat-button" onClick={() => { onNewChat(); onClose(); }}>
          <Plus size={18} aria-hidden="true" />
          <span>New Chat</span>
        </button>
        <button
          type="button"
          className="icon-button mobile-only"
          onClick={onClose}
          aria-label="Close sidebar"
        >
          <X size={18} aria-hidden="true" />
        </button>
      </div>

      <div className="sidebar-list">
        {isLoading && conversations.length === 0 ? (
          <p className="sidebar-empty">Loading conversations...</p>
        ) : conversations.length === 0 ? (
          <p className="sidebar-empty">No conversations yet. Start a chat!</p>
        ) : (
          conversations.map((conversation) => {
            const isActive = conversation.id === activeConversationId;
            const isEditing = editingId === conversation.id;
            const isGenerating = generatingChatIds.includes(conversation.id);

            return (
              <div
                key={conversation.id}
                className={`conversation-item ${isActive ? 'active' : ''}`}
                role="button"
                tabIndex={0}
                onClick={() => {
                  if (!isEditing) {
                    onSelect(conversation.id);
                    onClose();
                  }
                }}
                onKeyDown={(event) => {
                  if ((event.key === 'Enter' || event.key === ' ') && !isEditing) {
                    event.preventDefault();
                    onSelect(conversation.id);
                    onClose();
                  }
                }}
              >
                <MessageSquare size={15} className="conversation-icon" aria-hidden="true" />

                {isEditing ? (
                  <form className="rename-form" onSubmit={(event) => saveEdit(conversation.id, event)}>
                    <input
                      type="text"
                      value={draftTitle}
                      onChange={(event) => setDraftTitle(event.target.value)}
                      onClick={(event) => event.stopPropagation()}
                      autoFocus
                      aria-label="Rename conversation"
                    />
                    <button type="submit" className="icon-button" aria-label="Save title">
                      <Check size={14} aria-hidden="true" />
                    </button>
                    <button type="button" className="icon-button" onClick={cancelEdit} aria-label="Cancel rename">
                      <X size={14} aria-hidden="true" />
                    </button>
                  </form>
                ) : (
                  <>
                    <div className="conversation-meta">
                      <span className="conversation-title">{conversation.title}</span>
                      <span className="conversation-count">
                        {isGenerating ? (
                          <span className="generating-badge">
                            <span className="generating-dot" aria-hidden="true" />
                            Generating...
                          </span>
                        ) : (
                          `${conversation.message_count ?? 0} messages`
                        )}
                      </span>
                    </div>

                    <div className="conversation-actions">
                      <button
                        type="button"
                        className="icon-button"
                        onClick={(event) => startEdit(conversation, event)}
                        aria-label={`Rename ${conversation.title}`}
                      >
                        <Pencil size={13} aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        className="icon-button danger"
                        onClick={(event) => {
                          event.stopPropagation();
                          onDelete(conversation.id);
                        }}
                        aria-label={`Delete ${conversation.title}`}
                      >
                        <Trash2 size={13} aria-hidden="true" />
                      </button>
                    </div>
                  </>
                )}
              </div>
            );
          })
        )}
      </div>
    </aside>
  );
}

export default ConversationSidebar;
