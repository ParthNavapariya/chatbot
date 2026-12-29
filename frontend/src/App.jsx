import { useEffect, useState } from 'react';
import AuthForm from './components/auth/AuthForm';
import ChatPage from './pages/ChatPage';
import { saveActiveConversationId } from './hooks/useChat';
import { getStoredToken, setUnauthorizedHandler } from './services/api';
import { fetchCurrentUser, logoutUser } from './services/authService';
import './App.css';
import './styles/chat.css';

function App() {
  const [user, setUser] = useState(null);
  const [isCheckingAuth, setIsCheckingAuth] = useState(() => Boolean(getStoredToken()));

  useEffect(() => {
    setUnauthorizedHandler(() => {
      saveActiveConversationId(null);
      logoutUser();
      setUser(null);
    });

    if (!getStoredToken()) {
      setIsCheckingAuth(false);
      return;
    }

    fetchCurrentUser()
      .then((currentUser) => setUser(currentUser))
      .catch(() => {
        logoutUser();
        setUser(null);
      })
      .finally(() => setIsCheckingAuth(false));

    return () => setUnauthorizedHandler(null);
  }, []);

  function handleLogout() {
    saveActiveConversationId(null);
    logoutUser();
    setUser(null);
  }

  if (isCheckingAuth) {
    return (
      <div className="app auth-page">
        <p className="loading-history">Checking session...</p>
      </div>
    );
  }

  return (
    <div className="app">
      {user ? (
        <ChatPage user={user} onLogout={handleLogout} />
      ) : (
        <AuthForm onAuthenticated={(loggedInUser) => setUser(loggedInUser)} />
      )}
    </div>
  );
}

export default App;
