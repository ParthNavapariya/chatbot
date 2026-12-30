import ChatMessage from './ChatMessage';

function MessageList({ messages, onEditMessage }) {
  return (
    <div className="message-list">
      {/* Render a ChatMessage component for every message. */}
      {messages.map((message) => (
        <ChatMessage
          key={message.id}
          message={message}
          onEditMessage={onEditMessage}
        />
      ))}
    </div>
  );
}

export default MessageList;