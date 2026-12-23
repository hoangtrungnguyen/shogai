// What the app says when the server doesn't answer (src/reach.ts).
import assert from "node:assert/strict";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { afterEach, describe, it } from "node:test";
import { reach, UNREACHABLE } from "../src/reach.ts";

const realFetch = globalThis.fetch;
const failWith = (e: unknown) => {
  globalThis.fetch = () => Promise.reject(e);
};

describe("reach", () => {
  afterEach(() => {
    globalThis.fetch = realFetch;
  });

  it("says that the server can't be reached once it has stopped", async () => {
    const server = createServer((_, res) => res.end("hi"));
    await new Promise<void>((ready) => server.listen(0, "127.0.0.1", ready));
    const url = `http://127.0.0.1:${(server.address() as AddressInfo).port}/`;
    const init = { headers: { connection: "close" } };
    assert.equal(await (await reach(url, init)).text(), "hi");
    await new Promise((closed) => server.close(closed));
    await assert.rejects(reach(url, init), { message: UNREACHABLE });
  });

  it("replaces each browser's own words", async () => {
    for (const words of ["Failed to fetch", "Load failed", "NetworkError when attempting to fetch resource."]) {
      failWith(new TypeError(words));
      await assert.rejects(reach("/api/people"), { message: UNREACHABLE });
    }
  });

  it("says so too when a proxy answers for a stopped backend", async () => {
    globalThis.fetch = () => Promise.resolve(new Response("", { status: 502, headers: { "content-type": "text/plain" } }));
    await assert.rejects(reach("/api/people"), { message: UNREACHABLE });
    const own = Response.json({ detail: "The relay did not answer." }, { status: 502 });
    globalThis.fetch = () => Promise.resolve(own);
    assert.equal(await reach("/api/relay/sync"), own);
  });

  it("leaves a cancelled request and the server's own errors alone", async () => {
    failWith(new DOMException("The user aborted a request.", "AbortError"));
    await assert.rejects(reach("/api/chat"), { name: "AbortError" });
    const answer = new Response("{}", { status: 422 });
    globalThis.fetch = () => Promise.resolve(answer);
    assert.equal(await reach("/api/people"), answer);
  });
});
