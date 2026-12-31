import { afterEach, describe, expect, it, vi } from "vitest";

import { TEST_BASE_URL, TEST_TOKEN } from "../test/constants";
import { FakeCore } from "../test/fakeBackend";
import { resolveRuntimeConfig, SoraApi, SoraApiError, toTurnError } from "./api";

const { invokeMock } = vi.hoisted(() => ({ invokeMock: vi.fn() }));

vi.mock("@tauri-apps/api/core", () => ({
  invoke: invokeMock,
}));

function stubCore() {
  const core = new FakeCore();
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => core.handle(input, init));
  vi.stubGlobal("fetch", fetchMock);
  return { core, fetchMock };
}

function api() {
  return new SoraApi({ apiBaseUrl: `${TEST_BASE_URL}/`, token: TEST_TOKEN });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  invokeMock.mockReset();
  const internals = window as unknown as Record<string, unknown>;
  delete internals.__TAURI_INTERNALS__;
});

describe("resolveRuntimeConfig", () => {
  it("reads the browser development settings from Vite env", async () => {
    vi.stubEnv("VITE_SORA_API_BASE", "http://127.0.0.1:9000/");
    vi.stubEnv("VITE_SORA_API_TOKEN", "dev-token-123");
    await expect(resolveRuntimeConfig()).resolves.toEqual({
      apiBaseUrl: "http://127.0.0.1:9000",
      token: "dev-token-123",
    });
    expect(invokeMock).not.toHaveBeenCalled();
  });

  it("falls back to a local default base and empty token in a bare browser", async () => {
    vi.stubEnv("VITE_SORA_API_BASE", "");
    vi.stubEnv("VITE_SORA_API_TOKEN", "");
    await expect(resolveRuntimeConfig()).resolves.toEqual({
      apiBaseUrl: "http://127.0.0.1:8765",
      token: "",
    });
  });

  it("asks the Tauri shell for the backend URL and per-launch token", async () => {
    const internals = window as unknown as Record<string, unknown>;
    internals.__TAURI_INTERNALS__ = {};
    invokeMock.mockResolvedValue({
      apiBaseUrl: "http://127.0.0.1:9123/",
      token: "launch-token-abc",
      managed: true,
      startupError: null,
    });

    await expect(resolveRuntimeConfig()).resolves.toEqual({
      apiBaseUrl: "http://127.0.0.1:9123",
      token: "launch-token-abc",
      managed: true,
      startupError: null,
    });
    expect(invokeMock).toHaveBeenCalledWith("get_backend_config");
  });

  it("passes through a managed-core startup failure reported by the shell", async () => {
    const internals = window as unknown as Record<string, unknown>;
    internals.__TAURI_INTERNALS__ = {};
    invokeMock.mockResolvedValue({
      apiBaseUrl: "http://127.0.0.1:9123",
      token: "launch-token-abc",
      managed: true,
      startupError: "SORA Core runtime was not found.",
    });

    const config = await resolveRuntimeConfig();
    expect(config.managed).toBe(true);
    expect(config.startupError).toBe("SORA Core runtime was not found.");
  });
});

describe("SoraApi", () => {
  it("sends bearer auth and JSON bodies to the versioned API", async () => {
    const { core, fetchMock } = stubCore();
    const client = api();

    const created = await client.createConversation();
    expect(created.id).toBe("cnv_1");
    expect(fetchMock).toHaveBeenCalledWith(
      "http://127.0.0.1:8765/api/v1/conversations",
      expect.objectContaining({ method: "POST", body: "{}" }),
    );
    const headers = new Headers(fetchMock.mock.calls[0]?.[1]?.headers);
    expect(headers.get("Authorization")).toBe(`Bearer ${TEST_TOKEN}`);
    expect(headers.get("Content-Type")).toBe("application/json");

    const accepted = await client.sendMessage("cnv_1", "Hello there", "client-42");
    expect(accepted.conversation_id).toBe("cnv_1");
    expect(accepted.duplicate).toBe(false);
    expect(accepted.user_message.content).toBe("Hello there");
    const sendRequest = core.requests.find((request) => request.method === "POST" && request.path.endsWith("/messages"));
    expect(sendRequest?.body).toEqual({ content: "Hello there", client_message_id: "client-42" });

    const patched = await client.updateModeOverride("cnv_1", "focus");
    expect(patched.mode_override).toBe("focus");
    const cleared = await client.updateModeOverride("cnv_1", "auto");
    expect(cleared.mode_override).toBeNull();

    const detail = await client.getConversation("cnv_1");
    expect(detail.messages).toHaveLength(1);
    expect(detail.messages[0]?.role).toBe("user");

    const list = await client.listConversations();
    expect(list).toHaveLength(1);

    const health = await client.health();
    expect(health.status).toBe("ok");
    expect(health.model.available).toBe(true);

    const info = await client.systemInfo();
    expect(info.max_user_message_chars).toBe(8000);

    const presence = await client.getPresence();
    expect(presence.state).toBe("dormant");
    const activated = await client.activatePresence();
    expect(activated.state).toBe("activated");
    expect(activated.since).not.toBe(presence.since);
    const dismissed = await client.dismissPresence();
    expect(dismissed.state).toBe("dormant");

    core.addApproval({ id: "apr_1" });
    const decided = await client.decideApproval("apr_1", "approved");
    expect(decided.approval.id).toBe("apr_1");
    expect(decided.approval.status).toBe("approved");
    expect(decided.task.id).toBe("tsk_1");
    const decisionRequest = core.requests.find(
      (request) => request.path === "/api/v1/approvals/apr_1/decision",
    );
    expect(decisionRequest?.method).toBe("POST");
    expect(decisionRequest?.body).toEqual({ decision: "approved" });
    expect(decisionRequest?.authorization).toBe(`Bearer ${TEST_TOKEN}`);
    // The fake core mirrors the real one: an approval moves presence forward.
    expect((await client.getPresence()).state).toBe("executing");
  });

  it("surfaces a refused approval decision as a typed API error", async () => {
    const { core } = stubCore();
    core.addApproval({ id: "apr_done", status: "rejected" });
    const error = (await api()
      .decideApproval("apr_done", "approved")
      .catch((caught: unknown) => caught)) as SoraApiError;
    expect(error).toBeInstanceOf(SoraApiError);
    expect(error.status).toBe(409);
    expect(error.code).toBe("APPROVAL_ALREADY_DECIDED");
    expect(error.message).toContain("already rejected");

    const missing = await api()
      .decideApproval("apr_missing", "rejected")
      .catch((caught: unknown) => caught);
    expect(missing).toBeInstanceOf(SoraApiError);
    expect((missing as SoraApiError).code).toBe("NOT_FOUND");
  });

  it("refuses activation while the fake core reports a busy state", async () => {
    const { core } = stubCore();
    core.setPresence("thinking", {}, "cnv_1", "trn_1");
    const client = api();

    const afterActivate = await client.activatePresence();
    expect(afterActivate.state).toBe("thinking");
    expect(afterActivate.turn_id).toBe("trn_1");
    const afterDismiss = await client.dismissPresence();
    expect(afterDismiss.state).toBe("thinking");
  });

  it("encodes conversation and approval ids in request paths", async () => {
    const { fetchMock } = stubCore();
    await expect(api().getConversation("weird/id")).rejects.toBeInstanceOf(SoraApiError);
    expect(fetchMock.mock.calls[0]?.[0]).toBe(
      "http://127.0.0.1:8765/api/v1/conversations/weird%2Fid",
    );
    await expect(api().decideApproval("weird/id", "rejected")).rejects.toBeInstanceOf(SoraApiError);
    expect(fetchMock.mock.calls[1]?.[0]).toBe(
      "http://127.0.0.1:8765/api/v1/approvals/weird%2Fid/decision",
    );
  });

  it("maps an error envelope to SoraApiError with code, trace and retryability", async () => {
    const { core } = stubCore();
    core.failNextWith(503, "MODEL_UNAVAILABLE", "Ollama is not reachable.");

    const error = await api()
      .listConversations()
      .catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(SoraApiError);
    const apiError = error as SoraApiError;
    expect(apiError.status).toBe(503);
    expect(apiError.code).toBe("MODEL_UNAVAILABLE");
    expect(apiError.message).toBe("Ollama is not reachable.");
    expect(apiError.retryable).toBe(false);
    expect(apiError.traceId).toBe("err_test");
  });

  it("falls back to an HTTP error when the failure body is not JSON", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html>gateway error</html>", { status: 502 })),
    );
    const error = (await api()
      .health()
      .catch((caught: unknown) => caught)) as SoraApiError;
    expect(error).toBeInstanceOf(SoraApiError);
    expect(error.status).toBe(502);
    expect(error.code).toBe("HTTP_ERROR");
    expect(error.message).toContain("502");
  });

  it("maps network failures to a retryable CORE_UNREACHABLE error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("connect ECONNREFUSED");
      }),
    );
    const error = (await api()
      .health()
      .catch((caught: unknown) => caught)) as SoraApiError;
    expect(error).toBeInstanceOf(SoraApiError);
    expect(error.status).toBe(0);
    expect(error.code).toBe("CORE_UNREACHABLE");
    expect(error.retryable).toBe(true);
    expect(error.message).toContain("http://127.0.0.1:8765");
    expect(error.message).toContain("ECONNREFUSED");
  });
});

describe("toTurnError", () => {
  it("normalises API, generic and unknown errors", () => {
    const apiError = new SoraApiError("Busy.", { status: 503, code: "CORE_BUSY", retryable: true });
    expect(toTurnError(apiError)).toEqual({ code: "CORE_BUSY", message: "Busy.", retryable: true });
    expect(toTurnError(new Error("Something broke"))).toMatchObject({
      code: "CORE_UNREACHABLE",
      retryable: true,
    });
    expect(toTurnError("weird")).toMatchObject({ code: "UNKNOWN_ERROR", retryable: true });
  });
});
