import ChatMessage from './ChatMessage';

function MessageList({ messages }) {
  return (
    <div className="message-list">
      {/* Render a ChatMessage component for every message. */}
      {messages.map((message) => (
        <ChatMessage
          key={message.id}
          message={message}
        />
      ))}
    </div>
  );
}

export default MessageList;