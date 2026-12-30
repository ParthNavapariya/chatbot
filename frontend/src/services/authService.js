import { apiRequest, clearStoredToken, setStoredToken } from './api';

export async function registerUser({ username, password }, guest = false) {
  const data = await apiRequest('/api/auth/register/', {
    method: 'POST',
    auth: false,
    body: { username, password },
  });
  setStoredToken(data.token, guest);
  return data;
}

export async function loginUser({ username, password }) {
  const data = await apiRequest('/api/auth/login/', {
    method: 'POST',
    auth: false,
    body: { username, password },
  });
  setStoredToken(data.token);
  return data;
}

export async function fetchCurrentUser() {
  return apiRequest('/api/auth/me/');
}

export function logoutUser() {
  clearStoredToken();
}
