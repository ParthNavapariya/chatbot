import { useEffect, useRef, useState } from 'react';
import { CircleAlert } from 'lucide-react';
import ChatHeader from '../components/chat/ChatHeader';
import ConversationSidebar from '../components/chat/ConversationSidebar';
import MessageList from '../components/chat/MessageList';
import ChatInput from '../components/chat/ChatInput';
import TypingIndicator from '../components/chat/TypingIndicator';
import useChat from '../hooks/useChat';
import '../styles/chat.css';

function ChatPage({ user, onLogout }) {
  const {
    conversations,
    activeConversation,
    activeConversationId,
    generatingChatIds,
    messages,
    isLoading,
    isStreaming,
    isLoadingConversations,
    isLoadingMessages,
    error,
    health,
    startNewChat,
    selectConversation,
    renameConversation,
    removeConversation,
    editMessage,
    stopGeneration,
    handleSendMessage,
  } = useChat();

  const [sidebarOpen, setSidebarOpen] = useState(false);
  const conversationRef = useRef(null);

  useEffect(() => {
    const container = conversationRef.current;
    if (container) {
      container.scrollTop = container.scrollHeight;
    }
  }, [messages, isLoading, error]);

  return (
    <div className="workspace-layout">
      <ConversationSidebar
        conversations={conversations}
        activeConversationId={activeConversationId}
        generatingChatIds={generatingChatIds}
        isLoading={isLoadingConversations}
        isOpen={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        onNewChat={startNewChat}
        onSelect={selectConversation}
        onRename={renameConversation}
        onDelete={removeConversation}
      />

      <main className="chat-page">
        <ChatHeader
          user={user}
          activeConversation={activeConversation}
          health={health}
          onToggleSidebar={() => setSidebarOpen((prev) => !prev)}
          onLogout={onLogout}
        />

        <section
          className="conversation-area"
          ref={conversationRef}
          aria-label="Conversation"
        >
          {isLoadingMessages ? (
            <p className="loading-history">Loading conversation history...</p>
          ) : (
            <MessageList messages={messages} onEditMessage={editMessage} />
          )}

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
            onStopGeneration={stopGeneration}
            isLoading={isLoading || isStreaming}
          />
        </footer>
      </main>
    </div>
  );
}

export default ChatPage;
