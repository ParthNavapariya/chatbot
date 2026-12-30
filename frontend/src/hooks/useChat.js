import { useCallback, useEffect, useState } from 'react';
import {
  checkHealth,
  deleteConversation,
  generateUserStories,
  getConversation,
  listConversations,
  listUserStories,
  refineUserStory,
  sendMessageStream,
  updateConversation,
  updateMessageContent,
} from '../services/chatService';

const ACTIVE_CONVERSATION_KEY = 'chatbot_active_conversation_id';

const WELCOME_MESSAGE = {
  id: 'welcome',
  role: 'assistant',
  content: 'Hello! How can I help you today?',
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
  const [stories, setStories] = useState([]);
  const [duplicateWarnings, setDuplicateWarnings] = useState([]);
  const [isLoadingStories, setIsLoadingStories] = useState(false);
  const [isGeneratingStories, setIsGeneratingStories] = useState(false);
  const [refiningStoryId, setRefiningStoryId] = useState(null);
  const [storiesError, setStoriesError] = useState('');

  const loadStories = useCallback(async (conversationId) => {
    if (!conversationId) {
      setStories([]);
      setDuplicateWarnings([]);
      setStoriesError('');
      return;
    }
    setIsLoadingStories(true);
    setStoriesError('');
    try {
      const data = await listUserStories(conversationId);
      setStories(Array.isArray(data?.stories) ? data.stories : []);
    } catch (requestError) {
      setStoriesError(requestError.message || 'Unable to load user stories.');
    } finally {
      setIsLoadingStories(false);
    }
  }, []);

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
      setDuplicateWarnings([]);
      loadStories(conversationId);
    } catch (requestError) {
      if (requestError.status === 404 && silentNotFound) {
        setActiveConversationId(null);
        saveActiveConversationId(null);
        setMessages([WELCOME_MESSAGE]);
        setStories([]);
        setDuplicateWarnings([]);
      } else {
        setError(requestError.message || 'Unable to load conversation history.');
      }
    } finally {
      setIsLoadingMessages(false);
    }
  }, [loadStories]);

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
    setStories([]);
    setDuplicateWarnings([]);
    setStoriesError('');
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

  const editMessage = useCallback(
    async (messageId, content) => {
      if (!activeConversationId || !messageId) {
        throw new Error('Unable to save edit: no active conversation.');
      }
      const updated = await updateMessageContent(activeConversationId, messageId, content);
      setMessages((prev) =>
        prev.map((msg) => (msg.id === messageId ? { ...msg, ...updated } : msg))
      );
      setConversations((prev) => {
        const target = prev.find((item) => item.id === activeConversationId);
        if (!target) return prev;
        const rest = prev.filter((item) => item.id !== activeConversationId);
        return [target, ...rest];
      });
      return updated;
    },
    [activeConversationId]
  );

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
          setStories([]);
          setDuplicateWarnings([]);
          setStoriesError('');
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

  const handleGenerateStories = useCallback(
    async (requirements = '') => {
      if (!activeConversationId) {
        const message = 'Send a message first to create a conversation.';
        setStoriesError(message);
        throw new Error(message);
      }
      setIsGeneratingStories(true);
      setStoriesError('');
      try {
        const data = await generateUserStories(activeConversationId, requirements);
        const created = Array.isArray(data?.stories) ? data.stories : [];
        const overlaps = Array.isArray(data?.duplicate_or_overlapping_stories)
          ? data.duplicate_or_overlapping_stories
          : [];
        setStories((prev) => [...prev, ...created]);
        setDuplicateWarnings(overlaps);
        return created;
      } catch (requestError) {
        setStoriesError(requestError.message || 'Unable to generate user stories.');
        throw requestError;
      } finally {
        setIsGeneratingStories(false);
      }
    },
    [activeConversationId]
  );

  const handleRefineStory = useCallback(
    async (storyId, feedback) => {
      if (!activeConversationId || !storyId) {
        throw new Error('Unable to refine story: no active conversation.');
      }
      setRefiningStoryId(storyId);
      setStoriesError('');
      try {
        const updated = await refineUserStory(activeConversationId, storyId, feedback);
        setStories((prev) =>
          prev.map((item) => (item.id === storyId ? updated : item))
        );
        return updated;
      } catch (requestError) {
        setStoriesError(requestError.message || 'Unable to refine user story.');
        throw requestError;
      } finally {
        setRefiningStoryId(null);
      }
    },
    [activeConversationId]
  );

  const activeConversation = conversations.find((c) => c.id === activeConversationId) || null;

  return {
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
    setError,
    health,
    loadConversations,
    loadStories,
    startNewChat,
    selectConversation,
    renameConversation,
    removeConversation,
    editMessage,
    handleGenerateStories,
    handleRefineStory,
    handleSendMessage,
  };
}

export default useChat;
