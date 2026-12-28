import type { Run, StepLine } from "./types";

export const API = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

/** What went wrong, in the words of the service. `status` 0 means that it did not answer at all. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

interface Options {
  method?: "GET" | "POST";
  body?: unknown;
  signal?: AbortSignal;
}

async function send(token: string | null, path: string, { method = "GET", body, signal }: Options = {}) {
  let response: Response;
  try {
    response = await fetch(`${API}${path}`, {
      method,
      signal,
      cache: "no-store",
      headers: {
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError(0, "unreachable", `The API at ${API} does not answer.`);
  }
  if (!response.ok) throw await problem(response);
  return response;
}

async function problem(response: Response): Promise<ApiError> {
  try {
    const { error } = (await response.json()) as { error: { code: string; message: string } };
    return new ApiError(response.status, error.code, error.message);
  } catch {
    return new ApiError(response.status, "unknown", `The API answered with status ${response.status}.`);
  }
}

export async function call<T>(token: string | null, path: string, options?: Options): Promise<T> {
  return (await (await send(token, path, options)).json()) as T;
}

/** Asks a question and reports each step as it ends. The answer is one JSON document per line. */
export async function ask(
  token: string,
  body: { question: string; reveal?: boolean; purpose?: string },
  onStep: (step: StepLine) => void,
): Promise<Run> {
  const response = await send(token, "/api/v1/query/stream", { method: "POST", body });
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  const interrupted = () => new ApiError(0, "interrupted", "The connection ended before the answer was complete.");
  let rest = "";
  for (;;) {
    const { value, done } = await reader.read().catch(() => Promise.reject(interrupted()));
    rest += value ?? "";
    const lines = rest.split("\n");
    rest = lines.pop() ?? "";
    for (const line of lines) {
      if (!line) continue;
      const found = JSON.parse(line) as { step?: StepLine; run?: Run; error?: { code: string; message: string } };
      if (found.step) onStep(found.step);
      if (found.run) return found.run;
      if (found.error) throw new ApiError(500, found.error.code, found.error.message);
    }
    if (done) throw interrupted();
  }
}

/** The file keeps the name and the bytes that the service gave it, so its seal still holds. */
export async function download(token: string, path: string): Promise<void> {
  const response = await send(token, path);
  const name = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") ?? "")?.[1] ?? "download";
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
