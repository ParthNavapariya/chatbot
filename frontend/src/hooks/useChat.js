import { useCallback, useEffect, useRef, useState } from 'react';
import {
  cancelMessageStream,
  checkHealth,
  deleteConversation,
  getConversation,
  listConversations,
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

function createDraftKey() {
  return `draft-${crypto.randomUUID()}`;
}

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

function removeKey(obj, key) {
  if (!(key in obj)) return obj;
  const next = { ...obj };
  delete next[key];
  return next;
}

function useChat() {
  const initialConversationId = getSavedConversationId();
  const [conversations, setConversations] = useState([]);
  const [activeConversationId, setActiveConversationId] = useState(initialConversationId);
  const [activeChatKey, setActiveChatKey] = useState(
    () => initialConversationId || createDraftKey()
  );
  const [messagesByChat, setMessagesByChat] = useState({});
  const [streamStatusByChat, setStreamStatusByChat] = useState({});
  const [errorByChat, setErrorByChat] = useState({});
  const [isLoadingConversations, setIsLoadingConversations] = useState(false);
  const [isLoadingMessages, setIsLoadingMessages] = useState(false);
  const [globalError, setGlobalError] = useState('');
  const [health, setHealth] = useState(null);

  // Refs keep concurrent background streams isolated without stale closures.
  const activeChatKeyRef = useRef(activeChatKey);
  const activeConversationIdRef = useRef(activeConversationId);
  const streamsRef = useRef(new Map());
  const requestSeqRef = useRef(0);
  const historyFetchSeqRef = useRef(0);

  useEffect(() => {
    activeChatKeyRef.current = activeChatKey;
  }, [activeChatKey]);

  useEffect(() => {
    activeConversationIdRef.current = activeConversationId;
  }, [activeConversationId]);

  const setChatError = useCallback((chatKey, message) => {
    setErrorByChat((prev) => {
      if (!message) return removeKey(prev, chatKey);
      return { ...prev, [chatKey]: message };
    });
  }, []);

  const setChatStreamStatus = useCallback((chatKey, status) => {
    setStreamStatusByChat((prev) => {
      if (!status) return removeKey(prev, chatKey);
      return { ...prev, [chatKey]: status };
    });
  }, []);

  const loadConversations = useCallback(async () => {
    setIsLoadingConversations(true);
    try {
      const data = await listConversations();
      setConversations(Array.isArray(data?.results) ? data.results : []);
    } catch (requestError) {
      setGlobalError(requestError.message || 'Unable to load conversations.');
    } finally {
      setIsLoadingConversations(false);
    }
  }, []);

  const cancelStreamForKey = useCallback(
    (targetKey, { restoreMessages = true } = {}) => {
      const entry = streamsRef.current.get(targetKey);
      if (!entry) return;

      streamsRef.current.delete(targetKey);
      // Mark cancelled so any in-flight/late callbacks are ignored.
      entry.cancelled = true;
      entry.controller.abort();

      if (entry.streamId) {
        cancelMessageStream(entry.streamId).catch(() => {});
      }

      setChatStreamStatus(targetKey, null);
      setChatError(targetKey, '');

      if (restoreMessages) {
        setMessagesByChat((prev) => {
          const current = prev[targetKey] || [];
          const cleaned = current.filter(
            (msg) =>
              msg.id !== entry.tempUserId &&
              msg.id !== entry.realUserId &&
              msg.id !== entry.tempAssistantId
          );
          return {
            ...prev,
            [targetKey]: cleaned.length > 0 ? cleaned : [WELCOME_MESSAGE],
          };
        });

        if (entry.createdNewConversation && entry.conversationId) {
          setConversations((prev) =>
            prev.filter((item) => item.id !== entry.conversationId)
          );
        }

        if (
          entry.createdNewConversation &&
          activeChatKeyRef.current === targetKey &&
          entry.draftKey
        ) {
          setActiveConversationId(null);
          activeConversationIdRef.current = null;
          setActiveChatKey(entry.draftKey);
          activeChatKeyRef.current = entry.draftKey;
          saveActiveConversationId(null);
        }
      }
    },
    [setChatError, setChatStreamStatus]
  );

  const stopGeneration = useCallback(() => {
    cancelStreamForKey(activeChatKeyRef.current, { restoreMessages: true });
  }, [cancelStreamForKey]);

  const selectConversation = useCallback(
    async (conversationId, { silentNotFound = false } = {}) => {
      if (!conversationId) return;

      // Never cancel ongoing background generations when switching chats.
      setGlobalError('');
      setActiveConversationId(conversationId);
      activeConversationIdRef.current = conversationId;
      setActiveChatKey(conversationId);
      activeChatKeyRef.current = conversationId;
      saveActiveConversationId(conversationId);

      // If this chat is actively streaming, display its live state immediately.
      if (streamsRef.current.has(conversationId)) {
        setIsLoadingMessages(false);
        return;
      }

      const fetchId = ++historyFetchSeqRef.current;
      setIsLoadingMessages(true);
      try {
        const detail = await getConversation(conversationId);
        // Avoid overwriting a stream that started while history was fetching.
        if (streamsRef.current.has(conversationId)) return;

        const history = Array.isArray(detail?.messages) ? detail.messages : [];
        setMessagesByChat((prev) => ({
          ...prev,
          [conversationId]: history.length > 0 ? history : [WELCOME_MESSAGE],
        }));
      } catch (requestError) {
        if (requestError.status === 404 && silentNotFound) {
          if (activeConversationIdRef.current === conversationId) {
            const freshDraft = createDraftKey();
            setActiveConversationId(null);
            activeConversationIdRef.current = null;
            setActiveChatKey(freshDraft);
            activeChatKeyRef.current = freshDraft;
            saveActiveConversationId(null);
          }
        } else if (activeConversationIdRef.current === conversationId) {
          setChatError(
            conversationId,
            requestError.message || 'Unable to load conversation history.'
          );
        }
      } finally {
        if (historyFetchSeqRef.current === fetchId) {
          setIsLoadingMessages(false);
        }
      }
    },
    [setChatError]
  );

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

  // Cancel any remaining streams only on full hook unmount (e.g., logout).
  useEffect(() => {
    const activeStreams = streamsRef.current;
    return () => {
      for (const [, entry] of activeStreams.entries()) {
        entry.cancelled = true;
        entry.controller.abort();
        if (entry.streamId) {
          cancelMessageStream(entry.streamId).catch(() => {});
        }
      }
      activeStreams.clear();
    };
  }, []);

  const startNewChat = useCallback(() => {
    // Keep any ongoing chat generation running in the background.
    const freshDraft = createDraftKey();
    setActiveConversationId(null);
    activeConversationIdRef.current = null;
    setActiveChatKey(freshDraft);
    activeChatKeyRef.current = freshDraft;
    saveActiveConversationId(null);
    setGlobalError('');
  }, []);

  const renameConversation = useCallback(async (conversationId, newTitle) => {
    const trimmed = newTitle.trim();
    if (!trimmed) return;
    setGlobalError('');
    try {
      const updated = await updateConversation(conversationId, trimmed);
      setConversations((prev) =>
        prev.map((item) => (item.id === conversationId ? { ...item, ...updated } : item))
      );
    } catch (requestError) {
      setGlobalError(requestError.message || 'Unable to rename conversation.');
    }
  }, []);

  const removeConversation = useCallback(
    async (conversationId) => {
      setGlobalError('');
      // Cancel only the deleted conversation's stream (if any).
      cancelStreamForKey(conversationId, { restoreMessages: false });
      try {
        await deleteConversation(conversationId);
        setConversations((prev) => prev.filter((item) => item.id !== conversationId));
        setMessagesByChat((prev) => removeKey(prev, conversationId));
        setErrorByChat((prev) => removeKey(prev, conversationId));
        if (activeConversationIdRef.current === conversationId) {
          const freshDraft = createDraftKey();
          setActiveConversationId(null);
          activeConversationIdRef.current = null;
          setActiveChatKey(freshDraft);
          activeChatKeyRef.current = freshDraft;
          saveActiveConversationId(null);
        }
      } catch (requestError) {
        setGlobalError(requestError.message || 'Unable to delete conversation.');
      }
    },
    [cancelStreamForKey]
  );

  const editMessage = useCallback(async (messageId, content) => {
    const targetConversationId = activeConversationIdRef.current;
    if (!targetConversationId || !messageId) {
      throw new Error('Unable to save edit: no active conversation.');
    }
    const updated = await updateMessageContent(targetConversationId, messageId, content);
    setMessagesByChat((prev) => {
      const list = prev[targetConversationId] || [];
      return {
        ...prev,
        [targetConversationId]: list.map((msg) =>
          msg.id === messageId ? { ...msg, ...updated } : msg
        ),
      };
    });
    setConversations((prev) => {
      const target = prev.find((item) => item.id === targetConversationId);
      if (!target) return prev;
      const rest = prev.filter((item) => item.id !== targetConversationId);
      return [target, ...rest];
    });
    return updated;
  }, []);

  const handleSendMessage = useCallback(
    async (content) => {
      const trimmedContent = content.trim();
      const startKey = activeChatKeyRef.current;
      const startConversationId = activeConversationIdRef.current;

      // Block duplicate sends only in the SAME chat; other chats may run concurrently.
      if (!trimmedContent || streamsRef.current.has(startKey)) return;

      const requestId = ++requestSeqRef.current;
      const controller = new AbortController();
      const tempUserId = `temp-user-${crypto.randomUUID()}`;
      const tempAssistantId = `temp-assistant-${crypto.randomUUID()}`;
      let streamKey = startKey;
      let assistantStarted = false;

      const entry = {
        requestId,
        controller,
        streamId: null,
        cancelled: false,
        tempUserId,
        realUserId: tempUserId,
        tempAssistantId,
        draftKey: startConversationId === null ? startKey : null,
        conversationId: startConversationId,
        createdNewConversation: startConversationId === null,
      };
      streamsRef.current.set(streamKey, entry);

      const isCurrent = () =>
        !entry.cancelled &&
        streamsRef.current.get(streamKey)?.requestId === requestId &&
        !controller.signal.aborted;

      setGlobalError('');
      setChatError(streamKey, '');
      setChatStreamStatus(streamKey, 'loading');
      setMessagesByChat((prev) => {
        const existing = (prev[streamKey] || []).filter((msg) => msg.id !== 'welcome');
        return {
          ...prev,
          [streamKey]: [
            ...existing,
            { id: tempUserId, role: 'user', content: trimmedContent },
          ],
        };
      });

      try {
        await sendMessageStream({
          message: trimmedContent,
          conversationId: startConversationId,
          signal: controller.signal,
          onStart: (event) => {
            if (!isCurrent()) return;

            const realConversationId = event.conversation_id;
            entry.streamId = event.stream_id || null;
            entry.conversationId = realConversationId;

            if (event.user_message?.id) {
              entry.realUserId = event.user_message.id;
            }

            // Migrate a brand-new draft chat to its permanent DB UUID cleanly.
            if (streamKey !== realConversationId) {
              const oldKey = streamKey;
              streamKey = realConversationId;
              streamsRef.current.delete(oldKey);
              streamsRef.current.set(realConversationId, entry);

              setStreamStatusByChat((prev) => {
                const next = removeKey(prev, oldKey);
                return { ...next, [realConversationId]: prev[oldKey] || 'loading' };
              });
              setErrorByChat((prev) => removeKey(prev, oldKey));
              setMessagesByChat((prev) => {
                const oldList = prev[oldKey] || [];
                const updatedList = event.user_message?.id
                  ? oldList.map((msg) => (msg.id === tempUserId ? event.user_message : msg))
                  : oldList;
                const next = removeKey(prev, oldKey);
                return { ...next, [realConversationId]: updatedList };
              });

              // Switch view only if the user is still looking at that draft chat.
              if (activeChatKeyRef.current === oldKey) {
                setActiveConversationId(realConversationId);
                activeConversationIdRef.current = realConversationId;
                setActiveChatKey(realConversationId);
                activeChatKeyRef.current = realConversationId;
                saveActiveConversationId(realConversationId);
              }
              loadConversations();
            } else if (event.user_message?.id) {
              setMessagesByChat((prev) => ({
                ...prev,
                [streamKey]: (prev[streamKey] || []).map((msg) =>
                  msg.id === tempUserId ? event.user_message : msg
                ),
              }));
            }
          },
          onDelta: (chunk) => {
            if (!chunk || !isCurrent()) return;
            const targetKey = streamKey;
            if (!assistantStarted) {
              assistantStarted = true;
              setChatStreamStatus(targetKey, 'streaming');
              setMessagesByChat((prev) => ({
                ...prev,
                [targetKey]: [
                  ...(prev[targetKey] || []),
                  {
                    id: tempAssistantId,
                    role: 'assistant',
                    content: chunk,
                    isStreaming: true,
                  },
                ],
              }));
            } else {
              setMessagesByChat((prev) => ({
                ...prev,
                [targetKey]: (prev[targetKey] || []).map((msg) =>
                  msg.id === tempAssistantId
                    ? { ...msg, content: msg.content + chunk }
                    : msg
                ),
              }));
            }
          },
          onDone: (event) => {
            if (!isCurrent()) return;
            const targetKey = event.conversation_id || streamKey;
            if (event.reply) {
              setMessagesByChat((prev) => {
                const list = prev[targetKey] || [];
                const hasTemp = list.some((msg) => msg.id === tempAssistantId);
                return {
                  ...prev,
                  [targetKey]: hasTemp
                    ? list.map((msg) => (msg.id === tempAssistantId ? event.reply : msg))
                    : [...list, event.reply],
                };
              });
            }
          },
        });

        if (isCurrent()) {
          await loadConversations();
        }
      } catch (requestError) {
        if (requestError?.name === 'AbortError' || !isCurrent()) {
          return;
        }
        const targetKey = streamKey;
        setMessagesByChat((prev) => {
          const reverted = (prev[targetKey] || []).filter(
            (msg) =>
              msg.id !== tempUserId &&
              msg.id !== entry.realUserId &&
              msg.id !== tempAssistantId
          );
          return {
            ...prev,
            [targetKey]: reverted.length > 0 ? reverted : [WELCOME_MESSAGE],
          };
        });
        setChatError(
          targetKey,
          requestError.message || 'Unable to generate a response. Please try again.'
        );
      } finally {
        if (streamsRef.current.get(streamKey)?.requestId === requestId) {
          streamsRef.current.delete(streamKey);
          setChatStreamStatus(streamKey, null);
        }
      }
    },
    [loadConversations, setChatError, setChatStreamStatus]
  );

  const activeConversation =
    conversations.find((c) => c.id === activeConversationId) || null;
  const messages = messagesByChat[activeChatKey] || [WELCOME_MESSAGE];
  const activeStatus = streamStatusByChat[activeChatKey] || null;
  const isLoading = activeStatus === 'loading';
  const isStreaming = activeStatus === 'streaming';
  const error = errorByChat[activeChatKey] || globalError;
  const generatingChatIds = Object.keys(streamStatusByChat);

  return {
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
    setError: setGlobalError,
    health,
    loadConversations,
    startNewChat,
    selectConversation,
    renameConversation,
    removeConversation,
    editMessage,
    stopGeneration,
    handleSendMessage,
  };
}

export default useChat;
