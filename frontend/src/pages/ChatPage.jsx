import { useEffect, useRef, useState } from 'react';
import { CircleAlert } from 'lucide-react';
import ChatHeader from '../components/chat/ChatHeader';
import ConversationSidebar from '../components/chat/ConversationSidebar';
import MessageList from '../components/chat/MessageList';
import ChatInput from '../components/chat/ChatInput';
import TypingIndicator from '../components/chat/TypingIndicator';
import UserStoriesPanel from '../components/chat/UserStoriesPanel';
import useChat from '../hooks/useChat';
import '../styles/chat.css';

function ChatPage({ user, onLogout }) {
  const {
    conversations,
    activeConversation,
    activeConversationId,
    messages,
    stories,
    duplicateWarnings,
    isLoadingStories,
    isGeneratingStories,
    refiningStoryId,
    storiesError,
    isLoading,
    isStreaming,
    isLoadingConversations,
    isLoadingMessages,
    error,
    health,
    loadStories,
    startNewChat,
    selectConversation,
    renameConversation,
    removeConversation,
    editMessage,
    handleGenerateStories,
    handleRefineStory,
    handleSendMessage,
  } = useChat();

  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [storiesOpen, setStoriesOpen] = useState(false);
  const conversationRef = useRef(null);

  function handleToggleStories() {
    setStoriesOpen((prev) => {
      const next = !prev;
      if (next && activeConversationId) {
        loadStories(activeConversationId);
      }
      return next;
    });
  }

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
          storiesCount={stories.length}
          storiesOpen={storiesOpen}
          hasActiveConversation={Boolean(activeConversationId)}
          onToggleSidebar={() => setSidebarOpen((prev) => !prev)}
          onToggleStories={handleToggleStories}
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
            isLoading={isLoading || isStreaming}
          />
        </footer>
      </main>

      <UserStoriesPanel
        isOpen={storiesOpen}
        stories={stories}
        duplicateWarnings={duplicateWarnings}
        isLoading={isLoadingStories}
        isGenerating={isGeneratingStories}
        refiningStoryId={refiningStoryId}
        error={storiesError}
        hasActiveConversation={Boolean(activeConversationId)}
        onClose={() => setStoriesOpen(false)}
        onGenerate={handleGenerateStories}
        onRefine={handleRefineStory}
      />
    </div>
  );
}

export default ChatPage;
