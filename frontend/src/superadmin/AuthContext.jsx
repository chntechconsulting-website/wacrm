import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react';
import api, { TOKEN_KEY } from './api';

const AdminAuthContext = createContext(null);

const readToken = () => {
  try {
    return sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
};

const writeToken = (token) => {
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    // Session storage can be unavailable in hardened browsers. The in-memory
    // user state still works for the current tab.
  }
};

export function AdminAuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);
  const [sessionExpired, setSessionExpired] = useState(false);
  const [twoFactorChallenge, setTwoFactorChallenge] = useState(null);

  const clearSession = useCallback((expired = false) => {
    writeToken(null);
    setUser(null);
    setTwoFactorChallenge(null);
    setSessionExpired(expired);
  }, []);

  const refreshMe = useCallback(async () => {
    if (!readToken()) {
      setUser(null);
      setLoading(false);
      return null;
    }
    try {
      const response = await api.get('/superadmin/auth/me');
      setUser(response.data);
      return response.data;
    } catch (error) {
      if (error?.response?.status === 401) {
        clearSession(true);
      } else {
        setUser(null);
      }
      return null;
    } finally {
      setLoading(false);
    }
  }, [clearSession]);

  useEffect(() => {
    refreshMe();
  }, [refreshMe]);

  useEffect(() => {
    const onSessionExpired = () => clearSession(true);
    window.addEventListener('sa:session-expired', onSessionExpired);
    return () => {
      window.removeEventListener('sa:session-expired', onSessionExpired);
    };
  }, [clearSession]);

  const login = useCallback(async (username, password) => {
    setLoading(true);
    setSessionExpired(false);
    setTwoFactorChallenge(null);
    try {
      const response = await api.post('/superadmin/auth/login', {
        username,
        password,
      });
      const data = response.data || {};
      if (data.two_factor_required) {
        setTwoFactorChallenge({
          token: data.challenge_token,
          expiresIn: data.challenge_expires_in,
        });
        return {
          twoFactorRequired: true,
          challengeExpiresIn: data.challenge_expires_in,
        };
      }
      if (!data.access_token || !data.user) {
        throw new Error('The platform did not return a valid session.');
      }
      writeToken(data.access_token);
      setUser(data.user);
      return { user: data.user };
    } finally {
      setLoading(false);
    }
  }, []);

  const verifyTwoFactor = useCallback(
    async (code) => {
      if (!twoFactorChallenge?.token) {
        throw new Error('No pending two-factor challenge. Sign in again.');
      }
      setLoading(true);
      try {
        const response = await api.post('/superadmin/auth/2fa/verify', {
          challenge_token: twoFactorChallenge.token,
          code,
        });
        const data = response.data || {};
        if (!data.access_token || !data.user) {
          throw new Error('The platform did not return a valid session.');
        }
        writeToken(data.access_token);
        setUser(data.user);
        setTwoFactorChallenge(null);
        return { user: data.user };
      } finally {
        setLoading(false);
      }
    },
    [twoFactorChallenge],
  );

  const cancelTwoFactor = useCallback(() => {
    setTwoFactorChallenge(null);
  }, []);

  const logout = useCallback(async () => {
    setLoading(true);
    try {
      if (readToken()) {
        await api.post('/superadmin/auth/logout');
      }
    } catch {
      // The local session is cleared even if the server session is already gone.
    } finally {
      clearSession(false);
      setLoading(false);
    }
  }, [clearSession]);

  const value = useMemo(
    () => ({
      user,
      loading,
      sessionExpired,
      twoFactorChallenge,
      login,
      verifyTwoFactor,
      cancelTwoFactor,
      logout,
      refreshMe,
      refreshUser: refreshMe,
      clearSessionExpired: () => setSessionExpired(false),
      isAuthenticated: Boolean(user),
    }),
    [
      user,
      loading,
      sessionExpired,
      twoFactorChallenge,
      login,
      verifyTwoFactor,
      cancelTwoFactor,
      logout,
      refreshMe,
    ],
  );

  return (
    <AdminAuthContext.Provider value={value}>{children}</AdminAuthContext.Provider>
  );
}

export const useAdminAuth = () => {
  const ctx = useContext(AdminAuthContext);
  if (!ctx) {
    throw new Error('useAdminAuth must be used within an AdminAuthProvider');
  }
  return ctx;
};

export default AdminAuthContext;
