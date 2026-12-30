import { apiRequest, getStoredToken, notifyUnauthorized } from './api';

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');

export async function checkHealth() {
  return apiRequest('/api/health/', { auth: false });
}

export async function listConversations(page = 1) {
  return apiRequest(`/api/chat/conversations/?page=${page}`);
}

export async function createConversation(title = 'New Chat') {
  return apiRequest('/api/chat/conversations/', {
    method: 'POST',
    body: { title },
  });
}

export async function getConversation(conversationId) {
  return apiRequest(`/api/chat/conversations/${conversationId}/`);
}

export async function updateConversation(conversationId, title) {
  return apiRequest(`/api/chat/conversations/${conversationId}/`, {
    method: 'PATCH',
    body: { title },
  });
}

export async function deleteConversation(conversationId) {
  return apiRequest(`/api/chat/conversations/${conversationId}/`, {
    method: 'DELETE',
  });
}

export async function getConversationMessages(conversationId, page = 1) {
  return apiRequest(`/api/chat/conversations/${conversationId}/messages/?page=${page}`);
}

export async function updateMessageContent(conversationId, messageId, content) {
  return apiRequest(`/api/chat/conversations/${conversationId}/messages/${messageId}/`, {
    method: 'PATCH',
    body: { content },
  });
}

export async function sendMessage({ message, conversationId = null }) {
  if (conversationId) {
    return apiRequest(`/api/chat/conversations/${conversationId}/messages/`, {
      method: 'POST',
      body: { message },
    });
  }
  return apiRequest('/api/chat/messages/', {
    method: 'POST',
    body: { message },
  });
}

export async function cancelMessageStream(streamId) {
  if (!streamId) return null;
  return apiRequest('/api/chat/messages/stream/cancel/', {
    method: 'POST',
    body: { stream_id: streamId },
  });
}

export async function sendMessageStream({
  message,
  conversationId = null,
  onStart,
  onDelta,
  onDone,
  signal,
}) {
  const headers = { 'Content-Type': 'application/json' };
  const token = getStoredToken();
  if (token) {
    headers.Authorization = `Token ${token}`;
  }

  const body = conversationId
    ? { message, conversation_id: conversationId }
    : { message };

  const response = await fetch(`${API_BASE_URL}/api/chat/messages/stream/`, {
    method: 'POST',
    headers,
    body: JSON.stringify(body),
    signal,
  });

  if (response.status === 401) {
    notifyUnauthorized();
    throw new Error('Session expired. Please log in again.');
  }

  if (!response.ok) {
    let messageText = `Request failed with status ${response.status}`;
    try {
      const errData = await response.json();
      if (errData?.detail) messageText = errData.detail;
    } catch {
      // Keep default status error message.
    }
    throw new Error(messageText);
  }

  if (!response.body) {
    throw new Error('Streaming is not supported by this browser.');
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let finished = false;

  const abortError = () => {
    const err = new Error('Generation stopped.');
    err.name = 'AbortError';
    return err;
  };

  try {
    while (true) {
      if (signal?.aborted) {
        await reader.cancel().catch(() => {});
        throw abortError();
      }

      const { value, done } = await reader.read();
      if (signal?.aborted) {
        await reader.cancel().catch(() => {});
        throw abortError();
      }
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      const events = buffer.split('\n\n');
      buffer = events.pop() || '';

      for (const rawEvent of events) {
        if (signal?.aborted) {
          await reader.cancel().catch(() => {});
          throw abortError();
        }

        const line = rawEvent
          .split('\n')
          .find((entry) => entry.startsWith('data:'));
        if (!line) continue;

        const jsonText = line.slice(5).trim();
        if (!jsonText) continue;

        let event;
        try {
          event = JSON.parse(jsonText);
        } catch {
          continue;
        }

        if (event.type === 'start' && typeof onStart === 'function') {
          onStart(event);
        } else if (event.type === 'delta' && typeof onDelta === 'function') {
          onDelta(event.text || '');
        } else if (event.type === 'done') {
          if (!event.reply?.id || typeof event.reply.content !== 'string') {
            throw new Error('Incomplete response received. Please reload the conversation.');
          }
          finished = true;
          if (typeof onDone === 'function') onDone(event);
        } else if (event.type === 'error') {
          throw new Error(event.detail || 'AI streaming failed.');
        }
      }
    }
  } catch (error) {
    if (error?.name === 'AbortError' || signal?.aborted) {
      await reader.cancel().catch(() => {});
      throw abortError();
    }
    throw error;
  }

  if (signal?.aborted) {
    throw abortError();
  }

  if (!finished) {
    throw new Error('Stream ended unexpectedly before completing.');
  }
}
