import { Bot } from 'lucide-react';

function ChatHeader() {
  return (
    <header className="chat-header">
      <div className="agent-icon">
        <Bot size={26} aria-hidden="true" />
      </div>

      <div className="agent-info">
        <h1>AI Product Owner Agent</h1>
        <p>AI-powered assistant</p>
      </div>
    </header>
  );
}

export default ChatHeader;