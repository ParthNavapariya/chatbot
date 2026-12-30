import { Bot, ListChecks, LogOut, Menu } from 'lucide-react';

function ChatHeader({
  user,
  activeConversation,
  health,
  storiesCount = 0,
  storiesOpen = false,
  hasActiveConversation = false,
  onToggleSidebar,
  onToggleStories,
  onLogout,
}) {
  return (
    <header className="chat-header">
      <div className="header-left">
        <button
          type="button"
          className="icon-button mobile-only"
          onClick={onToggleSidebar}
          aria-label="Open conversations"
        >
          <Menu size={20} aria-hidden="true" />
        </button>

        <div className="agent-icon">
          <Bot size={22} aria-hidden="true" />
        </div>

        <div className="agent-info">
          <h1>{activeConversation ? activeConversation.title : 'AI Product Owner Agent'}</h1>
          <p>
            {health?.ai_provider
              ? `Powered by ${health.ai_provider}`
              : 'AI-powered assistant'}
          </p>
        </div>
      </div>

      <div className="header-right">
        <button
          type="button"
          className={`stories-toggle-button ${storiesOpen ? 'active' : ''}`}
          onClick={onToggleStories}
          disabled={!hasActiveConversation}
          aria-pressed={storiesOpen}
          title={
            hasActiveConversation
              ? 'Open User Stories & Acceptance Criteria'
              : 'Start a conversation first to generate user stories'
          }
        >
          <ListChecks size={16} aria-hidden="true" />
          <span>Stories</span>
          {storiesCount > 0 && <span className="stories-count">{storiesCount}</span>}
        </button>

        {user && (
          <div className="user-badge">
            <span>{user.username}</span>
          </div>
        )}

        <button
          type="button"
          className="icon-button"
          onClick={onLogout}
          aria-label="Logout"
          title="Logout"
        >
          <LogOut size={18} aria-hidden="true" />
        </button>
      </div>
    </header>
  );
}

export default ChatHeader;
