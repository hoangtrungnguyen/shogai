// Talking to the server, with clear words for when it doesn't answer. Tested in tests/reach.test.ts.

export const UNREACHABLE = "Can’t reach the Shōgai server. Is it still running?";

/** fetch, but when no answer comes at all it says so: browsers only say "Failed to fetch" or "Load failed". */
export async function reach(url: string, init?: RequestInit): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(url, init);
  } catch (e) {
    // Browsers throw a TypeError when the connection fails; a cancelled request is something else and stays as it is.
    throw e instanceof TypeError ? new Error(UNREACHABLE, { cause: e }) : e;
  }
  // A proxy in front of a stopped backend (Vite's, in scripts/dev.sh) answers for it with a bare 502. The backend's own
  // 502s, when the relay or Gemini fails, are JSON and say why.
  if (res.status === 502 && !res.headers.get("content-type")?.includes("json")) throw new Error(UNREACHABLE);
  return res;
}
