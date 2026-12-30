import { useState } from 'react';
import { Send, Square } from 'lucide-react';

function ChatInput({ onSendMessage, onStopGeneration, isLoading }) {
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
          isLoading ? 'Generating response... Click Stop to cancel' : 'Type your message...'
        }
        aria-label="Type your message"
        value={input}
        onChange={(event) => setInput(event.target.value)}
        disabled={isLoading}
      />

      {isLoading ? (
        <button
          type="button"
          className="stop-button"
          onClick={onStopGeneration}
          aria-label="Stop generating response"
          title="Stop generating"
        >
          <Square size={16} fill="currentColor" aria-hidden="true" />
        </button>
      ) : (
        <button
          type="submit"
          className="send-button"
          disabled={!input.trim()}
          aria-label="Send message"
        >
          <Send size={20} aria-hidden="true" />
        </button>
      )}
    </form>
  );
}

export default ChatInput;