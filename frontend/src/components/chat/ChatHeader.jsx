import { Bot, LogOut, Menu } from 'lucide-react';

function ChatHeader({
  user,
  activeConversation,
  health,
  onToggleSidebar,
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
