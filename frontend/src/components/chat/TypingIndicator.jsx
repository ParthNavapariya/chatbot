import { Bot } from 'lucide-react';

function TypingIndicator() {
  return (
    <div
      className="chat-message assistant-message"
      role="status"
      aria-label="AI is generating a response"
    >
      <div className="message-avatar">
        <Bot size={18} aria-hidden="true" />
      </div>

      <div className="message-bubble typing-indicator">
        <span className="typing-dot"></span>
        <span className="typing-dot"></span>
        <span className="typing-dot"></span>
      </div>
    </div>
  );
}

export default TypingIndicator;