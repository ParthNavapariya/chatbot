import { useState } from 'react';
import { sendMessage } from '../services/chatService';

const initialMessages = [
  {
    id: '1',
    role: 'assistant',
    content: 'Hello! How can I help you today?',
  },
];

function useChat() {
  const [messages, setMessages] = useState(initialMessages);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState('');

  async function handleSendMessage(content) {
    const trimmedContent = content.trim();

    // Prevent empty messages and simultaneous requests.
    if (!trimmedContent || isLoading) return;

    // Clear the error from the previous request.
    setError('');

    const userMessage = {
      id: crypto.randomUUID(),
      role: 'user',
      content: trimmedContent,
    };

    // Display the user's message immediately.
    setMessages((previousMessages) => [
      ...previousMessages,
      userMessage,
    ]);

    setIsLoading(true);

    try {
      const reply = await sendMessage(trimmedContent);

      const assistantMessage = {
        id: crypto.randomUUID(),
        role: 'assistant',
        content: reply,
      };

      // Append the assistant's response.
      setMessages((previousMessages) => [
        ...previousMessages,
        assistantMessage,
      ]);
    } catch (requestError) {
      console.error(
        'Failed to generate response:',
        requestError
      );

      setError(
        'Unable to generate a response. Please try again.'
      );
    } finally {
      setIsLoading(false);
    }
  }

  return {
    messages,
    isLoading,
    error,
    handleSendMessage,
  };
}

export default useChat;