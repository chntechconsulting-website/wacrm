import React, { createContext, useContext, useState, useEffect } from 'react';
import API from '../services/api';
import {
  clearAllRecordingCaches,
  clearRecordingCachesExceptUser,
  recordingUserKey,
} from '../utils/recordingCache';

const AuthContext = createContext();

export const AuthProvider = ({ children }) => {
  const [user, setUser] = useState(() => {
    try {
      const savedUser = localStorage.getItem('crm_user');
      return savedUser ? JSON.parse(savedUser) : null;
    } catch {
      return null;
    }
  });
  const [loading, setLoading] = useState(true);
  const [authError, setAuthError] = useState(null);

  const verifyToken = async () => {
    setLoading(true);
    setAuthError(null);

    try {
      const res = await API.get('/auth/me');
      await clearRecordingCachesExceptUser(recordingUserKey(res.data));
      setUser(res.data);
      localStorage.setItem('crm_user', JSON.stringify(res.data));
      setAuthError(null);
    } catch (err) {
      console.error('Token verification failed:', err);
      const status = err.response?.status;
      
      if (status === 401 || status === 403) {
        // Session cookie is definitively invalid or expired -> purge session
        await clearAllRecordingCaches();
        localStorage.removeItem('crm_user');
        setUser(null);
        setAuthError(null);
      } else {
        // Backend offline / 502 Bad Gateway / Network timeout
        // Check if we have cached user details from previous successful login
        const cachedUserStr = localStorage.getItem('crm_user');
        if (cachedUserStr) {
          try {
            const cachedUser = JSON.parse(cachedUserStr);
            setUser(cachedUser);
            // Allow user to proceed with cached credentials while noting connection error
            setAuthError(null);
          } catch {
            setAuthError(err.message || 'Server connection error');
          }
        } else {
          setAuthError(err.message || 'Server connection error');
        }
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    // Purge any token left by an older frontend build. Sessions now live in the
    // HttpOnly cookie and must never be readable by JavaScript again.
    try {
      localStorage.removeItem('crm_token');
    } catch {
      // localStorage may be unavailable in hardened browsers; ignore.
    }
    verifyToken();
  }, []);

  const login = async (username, password) => {
    // The backend sets an HttpOnly session cookie in this response. The web
    // app never receives or stores the raw JWT in JavaScript.
    const res = await API.post('/auth/login', { username, password });

    if (res.data?.two_factor_required) {
      return {
        twoFactorRequired: true,
        challengeToken: res.data.challenge_token,
      };
    }

    const { user: userData } = res.data;
    await clearRecordingCachesExceptUser(recordingUserKey(userData));
    localStorage.setItem('crm_user', JSON.stringify(userData));

    setUser(userData);
    setAuthError(null);
    return { twoFactorRequired: false, user: userData };
  };

  const verifyTwoFactor = async (challengeToken, code) => {
    const res = await API.post('/auth/2fa/verify', {
      challenge_token: challengeToken,
      code,
    });
    const userData = res.data?.user;
    if (!userData) {
      throw new Error('The server did not return a user session.');
    }
    await clearRecordingCachesExceptUser(recordingUserKey(userData));
    localStorage.setItem('crm_user', JSON.stringify(userData));
    setUser(userData);
    setAuthError(null);
    return userData;
  };

  const refreshUser = async () => {
    const res = await API.get('/auth/me');
    await clearRecordingCachesExceptUser(recordingUserKey(res.data));
    setUser(res.data);
    localStorage.setItem('crm_user', JSON.stringify(res.data));
    return res.data;
  };

  const logout = async () => {
    try {
      await API.post('/auth/logout');
    } catch (e) {
      // Ignore network errors on logout
    } finally {
      await clearAllRecordingCaches();
      localStorage.removeItem('crm_user');
      setUser(null);
      setAuthError(null);
    }
  };

  // Business Development flags come from the authenticated backend identity.
  // They are never inferred from role labels or display names on the client.
  const bdAccess = Boolean(user?.bd_access);
  const bdSpecialAdmin = Boolean(user?.bd_special_admin);
  const isBd = Boolean(user?.is_bd);
  const isBdManager = Boolean(user?.is_bd_manager);

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        authError,
        retryAuth: verifyToken,
        refreshUser,
        login,
        verifyTwoFactor,
        logout,
        bdAccess,
        bdSpecialAdmin,
        isBd,
        isBdManager
      }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = () => useContext(AuthContext);
