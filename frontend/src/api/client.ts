import type { ApiErrorPayload, AuthResponse } from "./types";

const API_PREFIX = "/api/v1";

let accessToken: string | null = null;
let refreshPromise: Promise<AuthResponse | null> | null = null;
let onSessionRefreshed: (auth: AuthResponse) => void = () => undefined;
let onSessionExpired: () => void = () => undefined;

export class ApiError extends Error {
  status: number;
  code: string;
  details: unknown;

  constructor(message: string, status: number, code = "request_failed", details?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export function setAccessToken(token: string | null): void {
  accessToken = token;
}

export function configureSessionHandlers(handlers: {
  onRefresh: (auth: AuthResponse) => void;
  onExpire: () => void;
}): void {
  onSessionRefreshed = handlers.onRefresh;
  onSessionExpired = handlers.onExpire;
}

async function parseError(response: Response): Promise<ApiError> {
  let payload: ApiErrorPayload | null = null;
  try {
    payload = (await response.json()) as ApiErrorPayload;
  } catch {
    payload = null;
  }
  const message =
    payload?.error?.message ??
    (response.status === 429
      ? "Too many requests. Please wait and try again."
      : `Request failed with status ${response.status}.`);
  return new ApiError(message, response.status, payload?.error?.code, payload?.error?.details);
}

export async function refreshSession(): Promise<AuthResponse | null> {
  if (refreshPromise) {
    return refreshPromise;
  }
  refreshPromise = (async () => {
    try {
      const response = await fetch(`${API_PREFIX}/auth/refresh`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
      });
      if (!response.ok) {
        return null;
      }
      const auth = (await response.json()) as AuthResponse;
      setAccessToken(auth.access_token);
      onSessionRefreshed(auth);
      return auth;
    } catch {
      return null;
    } finally {
      refreshPromise = null;
    }
  })();
  return refreshPromise;
}

interface RequestOptions {
  skipRefresh?: boolean;
}

export async function apiRequest<T>(
  path: string,
  init: RequestInit = {},
  options: RequestOptions = {}
): Promise<T> {
  const headers = new Headers(init.headers);
  if (accessToken) {
    headers.set("Authorization", `Bearer ${accessToken}`);
  }
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${API_PREFIX}${path}`, {
    ...init,
    headers,
    credentials: "include",
  });

  if (response.status === 401 && !options.skipRefresh) {
    const auth = await refreshSession();
    if (!auth) {
      setAccessToken(null);
      onSessionExpired();
      throw await parseError(response);
    }
    return apiRequest<T>(path, init, { skipRefresh: true });
  }

  if (!response.ok) {
    throw await parseError(response);
  }

  if (response.status === 204) {
    return undefined as T;
  }
  const text = await response.text();
  if (!text) {
    return undefined as T;
  }
  return JSON.parse(text) as T;
}

export const api = {
  get: <T>(path: string) => apiRequest<T>(path),
  post: <T>(path: string, body?: unknown) =>
    apiRequest<T>(path, {
      method: "POST",
      body: body === undefined ? undefined : JSON.stringify(body),
    }),
  patch: <T>(path: string, body: unknown) =>
    apiRequest<T>(path, { method: "PATCH", body: JSON.stringify(body) }),
  delete: <T>(path: string) => apiRequest<T>(path, { method: "DELETE" }),
};

export async function loginRequest(email: string, password: string): Promise<AuthResponse> {
  return apiRequest<AuthResponse>(
    "/auth/login",
    { method: "POST", body: JSON.stringify({ email, password }) },
    { skipRefresh: true }
  );
}

export async function registerRequest(payload: {
  email: string;
  password: string;
  full_name: string;
  org_name: string;
}): Promise<AuthResponse> {
  return apiRequest<AuthResponse>(
    "/auth/register",
    { method: "POST", body: JSON.stringify(payload) },
    { skipRefresh: true }
  );
}

export async function logoutRequest(): Promise<void> {
  try {
    await apiRequest<{ message: string }>(
      "/auth/logout",
      { method: "POST" },
      { skipRefresh: true }
    );
  } finally {
    setAccessToken(null);
  }
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.message;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return "Something went wrong.";
}
