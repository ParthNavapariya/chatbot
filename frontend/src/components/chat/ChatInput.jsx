import { useState } from 'react';
import { Send } from 'lucide-react';

function ChatInput({ onSendMessage, isLoading }) {
  const [input, setInput] = useState('');

  function handleSubmit(event) {
    event.preventDefault();

    const trimmedInput = input.trim();

    // Prevent empty or simultaneous submissions.
    if (!trimmedInput || isLoading) return;

    onSendMessage(trimmedInput);

    setInput('');
  }

  return (
    <form className="chat-input-form" onSubmit={handleSubmit}>
      <input
        type="text"
        className="chat-input"
        placeholder={
          isLoading ? 'Generating response...' : 'Type your message...'
        }
        aria-label="Type your message"
        value={input}
        onChange={(event) => setInput(event.target.value)}
        disabled={isLoading}
      />

      <button
        type="submit"
        className="send-button"
        disabled={!input.trim() || isLoading}
        aria-label="Send message"
      >
        <Send size={20} aria-hidden="true" />
      </button>
    </form>
  );
}

export default ChatInput;