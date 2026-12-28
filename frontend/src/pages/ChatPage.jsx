import { useEffect, useRef } from 'react';
import { CircleAlert } from 'lucide-react';
import ChatHeader from '../components/chat/ChatHeader';
import MessageList from '../components/chat/MessageList';
import ChatInput from '../components/chat/ChatInput';
import TypingIndicator from '../components/chat/TypingIndicator';
import useChat from '../hooks/useChat';
import '../styles/chat.css';

function ChatPage() {
  const {
    messages,
    isLoading,
    error,
    handleSendMessage,
  } = useChat();

  const conversationRef = useRef(null);

  // Scroll to the latest conversation content after rendering.
  useEffect(() => {
    const container = conversationRef.current;

    if (container) {
      container.scrollTop = container.scrollHeight;
    }
  }, [messages, isLoading, error]);

  return (
    <main className="chat-page">
      <ChatHeader />

      <section
        className="conversation-area"
        ref={conversationRef}
        aria-label="Conversation"
      >
        <MessageList messages={messages} />

        {isLoading && <TypingIndicator />}

        {error && (
          <div className="chat-error" role="alert">
            <CircleAlert size={18} aria-hidden="true" />
            <p>{error}</p>
          </div>
        )}
      </section>

      <footer className="chat-footer">
        <ChatInput
          onSendMessage={handleSendMessage}
          isLoading={isLoading}
        />
      </footer>
    </main>
  );
}

export default ChatPage;