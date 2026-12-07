import { afterEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "./client";

afterEach(() => vi.unstubAllGlobals());

function respond(status: number, body: unknown) {
  const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("api client", () => {
  it("turns the error envelope into an ApiError with the request id", async () => {
    respond(404, { code: "not_found", message: "unknown feeder", request_id: "abc123" });
    const err = await api.forecast("F99").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 404, code: "not_found", requestId: "abc123" });
  });

  it("treats 503 as unavailable (degraded), not as a bad request", async () => {
    respond(503, { code: "service_unavailable", message: "down", request_id: "r1" });
    const err = await api.forecastSummary().catch((e: unknown) => e);
    expect((err as ApiError).unavailable).toBe(true);
  });

  it("maps a network failure to an unavailable ApiError", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    const err = await api.forecastSummary().catch((e: unknown) => e);
    expect(err).toMatchObject({ status: 0, code: "network_error" });
    expect((err as ApiError).unavailable).toBe(true);
  });

  it("sends the Idempotency-Key with a decision", async () => {
    const fetchMock = respond(200, {});
    await api.decide("R1", {} as Parameters<typeof api.decide>[1], "key-1");
    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect((init.headers as Record<string, string>)["Idempotency-Key"]).toBe("key-1");
  });
});
