import { useCallback, useEffect, useState } from 'react';
import {
  checkHealth,
  deleteConversation,
  getConversation,
  listConversations,
  sendMessageStream,
  updateConversation,
} from '../services/chatService';

const ACTIVE_CONVERSATION_KEY = 'chatbot_active_conversation_id';

const WELCOME_MESSAGE = {
  id: 'welcome',
  role: 'assistant',
  content: 'Hello! Describe your project or ask a question to get started.',
  needs_clarification: false,
  clarification_questions: [],
};

function getSavedConversationId() {
  try {
    return localStorage.getItem(ACTIVE_CONVERSATION_KEY) || null;
  } catch {
    return null;
  }
}

export function saveActiveConversationId(conversationId) {
  try {
    if (conversationId) {
      localStorage.setItem(ACTIVE_CONVERSATION_KEY, conversationId);
    } else {
      localStorage.removeItem(ACTIVE_CONVERSATION_KEY);
    }
  } catch {
    // Ignore storage errors (e.g. private browsing restrictions).
  }
}

function useChat() {
  const [conversations, setConversations] = useState([]);
  const [activeConversationId, setActiveConversationId] = useState(() =>
    getSavedConversationId()
  );
  const [messages, setMessages] = useState([WELCOME_MESSAGE]);
  const [isLoading, setIsLoading] = useState(false);
  const [isStreaming, setIsStreaming] = useState(false);
  const [isLoadingConversations, setIsLoadingConversations] = useState(false);
  const [isLoadingMessages, setIsLoadingMessages] = useState(false);
  const [error, setError] = useState('');
  const [health, setHealth] = useState(null);

  const loadConversations = useCallback(async () => {
    setIsLoadingConversations(true);
    try {
      const data = await listConversations();
      setConversations(Array.isArray(data?.results) ? data.results : []);
    } catch (requestError) {
      setError(requestError.message || 'Unable to load conversations.');
    } finally {
      setIsLoadingConversations(false);
    }
  }, []);

  const selectConversation = useCallback(async (conversationId, { silentNotFound = false } = {}) => {
    if (!conversationId) return;
    setError('');
    setIsLoadingMessages(true);
    setActiveConversationId(conversationId);
    saveActiveConversationId(conversationId);
    try {
      const detail = await getConversation(conversationId);
      const history = Array.isArray(detail?.messages) ? detail.messages : [];
      setMessages(history.length > 0 ? history : [WELCOME_MESSAGE]);
    } catch (requestError) {
      if (requestError.status === 404 && silentNotFound) {
        setActiveConversationId(null);
        saveActiveConversationId(null);
        setMessages([WELCOME_MESSAGE]);
      } else {
        setError(requestError.message || 'Unable to load conversation history.');
      }
    } finally {
      setIsLoadingMessages(false);
    }
  }, []);

  useEffect(() => {
    loadConversations();
    checkHealth()
      .then((info) => setHealth(info))
      .catch(() => setHealth(null));

    const savedId = getSavedConversationId();
    if (savedId) {
      selectConversation(savedId, { silentNotFound: true });
    }
  }, [loadConversations, selectConversation]);

  const startNewChat = useCallback(() => {
    setActiveConversationId(null);
    saveActiveConversationId(null);
    setMessages([WELCOME_MESSAGE]);
    setError('');
  }, []);

  const renameConversation = useCallback(async (conversationId, newTitle) => {
    const trimmed = newTitle.trim();
    if (!trimmed) return;
    setError('');
    try {
      const updated = await updateConversation(conversationId, trimmed);
      setConversations((prev) =>
        prev.map((item) => (item.id === conversationId ? { ...item, ...updated } : item))
      );
    } catch (requestError) {
      setError(requestError.message || 'Unable to rename conversation.');
    }
  }, []);

  const removeConversation = useCallback(
    async (conversationId) => {
      setError('');
      try {
        await deleteConversation(conversationId);
        setConversations((prev) => prev.filter((item) => item.id !== conversationId));
        if (activeConversationId === conversationId) {
          setActiveConversationId(null);
          saveActiveConversationId(null);
          setMessages([WELCOME_MESSAGE]);
        }
      } catch (requestError) {
        setError(requestError.message || 'Unable to delete conversation.');
      }
    },
    [activeConversationId]
  );

  const handleSendMessage = useCallback(
    async (content) => {
      const trimmedContent = content.trim();
      if (!trimmedContent || isLoading || isStreaming) return;

      setError('');
      const tempUserId = `temp-user-${crypto.randomUUID()}`;
      const tempAssistantId = `temp-assistant-${crypto.randomUUID()}`;
      let realUserId = tempUserId;
      let assistantStarted = false;

      setMessages((prev) => {
        const cleaned = prev.filter((msg) => msg.id !== 'welcome');
        return [
          ...cleaned,
          { id: tempUserId, role: 'user', content: trimmedContent },
        ];
      });
      setIsLoading(true);
      setIsStreaming(false);

      try {
        await sendMessageStream({
          message: trimmedContent,
          conversationId: activeConversationId,
          onStart: (event) => {
            setActiveConversationId(event.conversation_id);
            saveActiveConversationId(event.conversation_id);
            if (event.user_message?.id) {
              realUserId = event.user_message.id;
              setMessages((prev) =>
                prev.map((msg) => (msg.id === tempUserId ? event.user_message : msg))
              );
            }
          },
          onDelta: (chunk) => {
            if (!chunk) return;
            if (!assistantStarted) {
              assistantStarted = true;
              setIsLoading(false);
              setIsStreaming(true);
              setMessages((prev) => [
                ...prev,
                {
                  id: tempAssistantId,
                  role: 'assistant',
                  content: chunk,
                  isStreaming: true,
                },
              ]);
            } else {
              setMessages((prev) =>
                prev.map((msg) =>
                  msg.id === tempAssistantId
                    ? { ...msg, content: msg.content + chunk }
                    : msg
                )
              );
            }
          },
          onDone: (event) => {
            setActiveConversationId(event.conversation_id);
            saveActiveConversationId(event.conversation_id);
            if (event.reply) {
              setMessages((prev) => {
                const hasTemp = prev.some((msg) => msg.id === tempAssistantId);
                if (hasTemp) {
                  return prev.map((msg) =>
                    msg.id === tempAssistantId ? event.reply : msg
                  );
                }
                return [...prev, event.reply];
              });
            }
          },
        });
        await loadConversations();
      } catch (requestError) {
        setMessages((prev) => {
          const reverted = prev.filter(
            (msg) =>
              msg.id !== tempUserId &&
              msg.id !== realUserId &&
              msg.id !== tempAssistantId
          );
          return reverted.length > 0 ? reverted : [WELCOME_MESSAGE];
        });
        setError(
          requestError.message || 'Unable to generate a response. Please try again.'
        );
      } finally {
        setIsLoading(false);
        setIsStreaming(false);
      }
    },
    [activeConversationId, isLoading, isStreaming, loadConversations]
  );

  const activeConversation = conversations.find((c) => c.id === activeConversationId) || null;

  return {
    conversations,
    activeConversation,
    activeConversationId,
    messages,
    isLoading,
    isStreaming,
    isLoadingConversations,
    isLoadingMessages,
    error,
    setError,
    health,
    loadConversations,
    startNewChat,
    selectConversation,
    renameConversation,
    removeConversation,
    handleSendMessage,
  };
}

export default useChat;
