import axios, { AxiosError, type AxiosRequestConfig } from "axios";
import {
  AI_PROXY_PATH,
  AI_REQUEST_TIMEOUT_MS,
  API_BASE_URL,
  API_ORIGIN,
} from "@/lib/config";

export class ApiError extends Error {
  status: number | null;
  code?: string | null;

  constructor(message: string, status: number | null, code?: string | null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

const http = axios.create({
  baseURL: API_BASE_URL,
  timeout: 20_000,
  headers: { Accept: "application/json" },
  // FastAPI expects repeated keys / no brackets; params are all scalars here.
  paramsSerializer: { indexes: null },
});

/** Drop undefined/null/"" so optional filters never reach the URL. */
export function cleanParams<T extends object>(params?: T): Record<string, unknown> | undefined {
  if (!params) return undefined;
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") out[k] = v;
  }
  return out;
}

export function toApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  if (axios.isAxiosError(err)) {
    const e = err as AxiosError<{ detail?: unknown; error_code?: string }>;
    if (!e.response) {
      return new ApiError(
        e.code === "ECONNABORTED"
          ? "The API took too long to respond."
          : "Cannot reach the NexaCRM API. Check that the backend is running.",
        null,
      );
    }
    const detail = e.response.data?.detail;
    let message = `Request failed (${e.response.status}).`;
    if (typeof detail === "string") message = detail;
    else if (Array.isArray(detail) && detail[0] && typeof detail[0] === "object" && "msg" in detail[0]) {
      message = String((detail[0] as { msg: unknown }).msg);
    }
    return new ApiError(message, e.response.status, e.response.data?.error_code ?? null);
  }
  return new ApiError(err instanceof Error ? err.message : "Unexpected error.", null);
}

export async function apiGet<T>(path: string, params?: object, config?: AxiosRequestConfig): Promise<T> {
  try {
    const res = await http.get<T>(path, { ...config, params: cleanParams(params) });
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}

/** Root-level endpoints (/health, /health/ready) live outside /api/v1. */
export async function apiGetRoot<T>(path: string, config?: AxiosRequestConfig): Promise<T> {
  try {
    const res = await axios.get<T>(`${API_ORIGIN}${path}`, { timeout: 8_000, ...config });
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}

/** Same-origin calls to our own Next.js route handlers. */
export async function localPost<T>(path: string): Promise<T> {
  try {
    const res = await axios.post<T>(path, undefined, { timeout: 15 * 60_000 });
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}

/**
 * AI requests go through our own `/api/ai` route handler, which attaches the
 * server-only X-Sync-API-Key. `signal` lets callers cancel a long generation.
 * The timeout is longer than the proxy's 60-second upstream deadline.
 */
const aiHttp = axios.create({
  baseURL: AI_PROXY_PATH,
  timeout: AI_REQUEST_TIMEOUT_MS,
  headers: { Accept: "application/json", "Content-Type": "application/json" },
  paramsSerializer: { indexes: null },
});

/** Local GET through the AI proxy. Supports an AbortSignal via `config`. */
export async function localGet<T>(
  path: string,
  params?: object,
  config?: AxiosRequestConfig,
): Promise<T> {
  try {
    const res = await aiHttp.get<T>(path, { ...config, params: cleanParams(params) });
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}

/** Local JSON POST through the AI proxy. Supports an AbortSignal via `config`. */
export async function localPostJson<T>(
  path: string,
  body?: unknown,
  config?: AxiosRequestConfig,
): Promise<T> {
  try {
    const res = await aiHttp.post<T>(path, body, config);
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}

/** Local JSON PATCH through the AI proxy. Supports an AbortSignal via `config`. */
export async function localPatchJson<T>(
  path: string,
  body?: unknown,
  config?: AxiosRequestConfig,
): Promise<T> {
  try {
    const res = await aiHttp.patch<T>(path, body, config);
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}
