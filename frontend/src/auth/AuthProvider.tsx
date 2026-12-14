import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import {
  configureSessionHandlers,
  loginRequest,
  logoutRequest,
  refreshSession,
  registerRequest,
  setAccessToken,
} from "../api/client";
import type { AuthResponse, Membership, User } from "../api/types";

const ORG_STORAGE_KEY = "aid.selectedOrg";

interface AuthContextValue {
  user: User | null;
  memberships: Membership[];
  orgId: string | null;
  org: Membership | null;
  role: string;
  canWrite: boolean;
  canAdmin: boolean;
  loading: boolean;
  setOrg: (orgId: string) => void;
  login: (email: string, password: string) => Promise<void>;
  register: (payload: {
    email: string;
    password: string;
    full_name: string;
    org_name: string;
  }) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function pickOrg(memberships: Membership[], stored: string | null): string | null {
  if (memberships.length === 0) {
    return null;
  }
  if (stored && memberships.some((item) => item.org_id === stored)) {
    return stored;
  }
  return memberships[0].org_id;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [memberships, setMemberships] = useState<Membership[]>([]);
  const [orgId, setOrgId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const applyAuth = useCallback((auth: AuthResponse) => {
    setUser(auth.user);
    setMemberships(auth.memberships);
    setAccessToken(auth.access_token);
    setOrgId((current) => current ?? pickOrg(auth.memberships, localStorage.getItem(ORG_STORAGE_KEY)));
  }, []);

  const clearAuth = useCallback(() => {
    setUser(null);
    setMemberships([]);
    setOrgId(null);
    setAccessToken(null);
  }, []);

  useEffect(() => {
    configureSessionHandlers({ onRefresh: applyAuth, onExpire: clearAuth });
    return () => configureSessionHandlers({ onRefresh: () => undefined, onExpire: () => undefined });
  }, [applyAuth, clearAuth]);

  useEffect(() => {
    let active = true;
    refreshSession()
      .then((auth) => {
        if (active && auth) {
          applyAuth(auth);
        }
      })
      .finally(() => {
        if (active) {
          setLoading(false);
        }
      });
    return () => {
      active = false;
    };
  }, [applyAuth]);

  const setOrg = useCallback((nextOrgId: string) => {
    setOrgId(nextOrgId);
    localStorage.setItem(ORG_STORAGE_KEY, nextOrgId);
  }, []);

  const login = useCallback(
    async (email: string, password: string) => {
      const auth = await loginRequest(email, password);
      applyAuth(auth);
      const next = pickOrg(auth.memberships, localStorage.getItem(ORG_STORAGE_KEY));
      if (next) {
        setOrg(next);
      }
    },
    [applyAuth, setOrg]
  );

  const register = useCallback(
    async (payload: {
      email: string;
      password: string;
      full_name: string;
      org_name: string;
    }) => {
      const auth = await registerRequest(payload);
      applyAuth(auth);
      const next = pickOrg(auth.memberships, null);
      if (next) {
        setOrg(next);
      }
    },
    [applyAuth, setOrg]
  );

  const logout = useCallback(async () => {
    try {
      await logoutRequest();
    } finally {
      localStorage.removeItem(ORG_STORAGE_KEY);
      clearAuth();
    }
  }, [clearAuth]);

  useEffect(() => {
    if (!memberships.some((item) => item.org_id === orgId)) {
      const next = pickOrg(memberships, localStorage.getItem(ORG_STORAGE_KEY));
      setOrgId(next);
    }
  }, [memberships, orgId]);

  const value = useMemo<AuthContextValue>(() => {
    const org = memberships.find((item) => item.org_id === orgId) ?? null;
    const role = org?.role ?? "";
    return {
      user,
      memberships,
      orgId,
      org,
      role,
      canWrite: ["owner", "admin", "member"].includes(role),
      canAdmin: ["owner", "admin"].includes(role),
      loading,
      setOrg,
      login,
      register,
      logout,
    };
  }, [user, memberships, orgId, loading, setOrg, login, register, logout]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return context;
}
