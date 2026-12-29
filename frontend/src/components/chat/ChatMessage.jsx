import { Bot, HelpCircle, User } from 'lucide-react';

function ChatMessage({ message }) {
  const isUser = message.role === 'user';
  const showClarifications =
    !isUser &&
    message.needs_clarification &&
    Array.isArray(message.clarification_questions) &&
    message.clarification_questions.length > 0;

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
        <p>
          {message.content}
          {message.isStreaming && (
            <span className="streaming-cursor" aria-hidden="true" />
          )}
        </p>

        {showClarifications && (
          <div className="clarification-box">
            <div className="clarification-title">
              <HelpCircle size={14} aria-hidden="true" />
              <span>Clarification needed</span>
            </div>
            <ol className="clarification-list">
              {message.clarification_questions.map((question, index) => (
                <li key={`${message.id}-q-${index}`}>{question}</li>
              ))}
            </ol>
          </div>
        )}
      </div>
    </div>
  );
}

export default ChatMessage;
