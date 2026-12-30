import { useEffect, useState } from 'react';
import { Bot, CircleAlert, ShieldCheck } from 'lucide-react';
import { loginUser, registerUser } from '../../services/authService';
import { checkHealth } from '../../services/chatService';

function AuthForm({ onAuthenticated }) {
  const [mode, setMode] = useState('login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [health, setHealth] = useState(null);

  useEffect(() => {
    checkHealth()
      .then((data) => setHealth(data))
      .catch(() => setHealth({ status: 'error', database: 'unreachable' }));
  }, []);

  async function handleSubmit(event, guest = false) {
    event.preventDefault();
    const trimmedUser = guest ? 'guest_' + crypto.randomUUID() : username.trim();
    const secret = guest ? crypto.randomUUID() : password;
    if (!trimmedUser || !secret) return;

    setError('');
    setIsSubmitting(true);
    try {
      const action = !guest && mode === 'login' ? loginUser : registerUser;
      const data = await action({ username: trimmedUser, password: secret }, guest);
      onAuthenticated(data.user);
    } catch (requestError) {
      setError(requestError.message || 'Authentication failed. Please try again.');
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <main className="auth-page">
      <section className="auth-card" aria-label={mode === 'login' ? 'Sign in' : 'Create account'}>
        <div className="auth-brand">
          <div className="agent-icon">
            <Bot size={26} aria-hidden="true" />
          </div>
          <div>
            <h1>AI Product Owner Agent</h1>
            <p>Sign in to access your conversations</p>
          </div>
        </div>

        {health && (
          <div
            className={`health-pill ${health.status === 'ok' ? 'health-ok' : 'health-error'}`}
          >
            <ShieldCheck size={14} aria-hidden="true" />
            <span>
              {health.status === 'ok'
                ? `API Online · DB: ${health.database} · AI: ${health.ai_provider}`
                : 'Backend API unavailable — start Django server on port 8000'}
            </span>
          </div>
        )}

        <div className="auth-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'login'}
            className={`auth-tab ${mode === 'login' ? 'active' : ''}`}
            onClick={() => {
              setMode('login');
              setError('');
            }}
          >
            Login
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'register'}
            className={`auth-tab ${mode === 'register' ? 'active' : ''}`}
            onClick={() => {
              setMode('register');
              setError('');
            }}
          >
            Register
          </button>
        </div>

        <form className="auth-form" onSubmit={handleSubmit}>
          <label className="form-field">
            <span>Username</span>
            <input
              type="text"
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              placeholder="Enter username"
              autoComplete="username"
              required
              disabled={isSubmitting}
            />
          </label>

          <label className="form-field">
            <span>Password</span>
            <input
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder={mode === 'register' ? 'At least 6 characters' : 'Enter password'}
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              minLength={mode === 'register' ? 6 : undefined}
              required
              disabled={isSubmitting}
            />
          </label>

          {error && (
            <div className="chat-error" role="alert">
              <CircleAlert size={16} aria-hidden="true" />
              <p>{error}</p>
            </div>
          )}

          <button
            type="submit"
            className="primary-button"
            disabled={isSubmitting || !username.trim() || !password}
          >
            {isSubmitting
              ? mode === 'login'
                ? 'Signing in...'
                : 'Creating account...'
              : mode === 'login'
                ? 'Sign In'
                : 'Create Account'}
          </button>
          <button type="button" className="primary-button" disabled={isSubmitting}
            onClick={(event) => handleSubmit(event, true)}>
            Continue as guest
          </button>
        </form>
      </section>
    </main>
  );
}

export default AuthForm;
