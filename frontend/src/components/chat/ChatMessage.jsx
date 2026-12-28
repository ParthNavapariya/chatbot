import { Bot, User } from 'lucide-react';

function ChatMessage({ message }) {
  const isUser = message.role === 'user';

  return (
    <div
      className={`chat-message ${
        isUser ? 'user-message' : 'assistant-message'
      }`}
    >
      <div className="message-avatar">
        {isUser ? (
          <User size={18} aria-hidden="true" />
        ) : (
          <Bot size={18} aria-hidden="true" />
        )}
      </div>

      <div className="message-bubble">
        <p>{message.content}</p>
      </div>
    </div>
  );
}

export default ChatMessage;