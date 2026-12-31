// #695: a running stage can be stopped from the board, and the answer is shown as it is.
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { JSDOM } from "jsdom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CardSchema, GitConnectionsSchema } from "./api";
import type { Card, StageRun } from "./api";
import BacklogView from "./BacklogView";
import { CardStageActions } from "./CardParts";
import PlanningBoard from "./PlanningBoard";

const api = vi.hoisted(() => ({
  fetchCards: vi.fn(),
  fetchSettings: vi.fn(),
  fetchGitConnections: vi.fn(),
  fetchPendingIssueStates: vi.fn(),
  fetchCardSyncState: vi.fn(),
  fetchProjects: vi.fn(),
}));
vi.mock("./api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./api")>()),
  ...api,
}));

const card = (stage: string, run: Partial<StageRun>): Card =>
  CardSchema.parse({
    card_key: "FCT-42",
    tenant_id: "default",
    title: "hangs in TFactory",
    acceptance_criteria: [],
    status: "in_progress",
    priority: 1,
    tier: "low",
    assignee: null,
    milestone: null,
    correlation_key: "FCT-42",
    repository_id: null,
    created_at: "2026-01-01",
    updated_at: "2026-01-01",
    stage_runs: {
      [stage]: { run_id: "run-1", revision: 3, repository_id: null, ...run },
    },
  });

let dom: JSDOM;
let root: Root;
let sent: { url: string; body: unknown }[];
let answer: object;
let httpStatus: number;

beforeEach(() => {
  answer = { outcome: "stopped", reason: null };
  dom = new JSDOM("<!doctype html><div id='root'></div>", { url: "https://cockpit.test/" });
  vi.stubGlobal("window", dom.window);
  vi.stubGlobal("document", dom.window.document);
  vi.stubGlobal("navigator", dom.window.navigator);
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  sent = [];
  httpStatus = 200;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") sent.push({ url, body: JSON.parse(init.body as string) });
    return Promise.resolve(new Response(JSON.stringify(answer), { status: httpStatus }));
  });
  api.fetchSettings.mockResolvedValue({ tenant: "default" });
  api.fetchGitConnections.mockResolvedValue(GitConnectionsSchema.parse({ connections: [] }));
  api.fetchPendingIssueStates.mockResolvedValue([]);
  api.fetchCardSyncState.mockResolvedValue(null);
  api.fetchProjects.mockResolvedValue([]);
  root = createRoot(dom.window.document.getElementById("root") as HTMLElement);
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const text = () => dom.window.document.body.textContent;
const button = (label: string) =>
  [...dom.window.document.querySelectorAll("button")].find((b) => b.textContent === label);
const click = async (label: string) => {
  await act(async () => {
    const found = button(label);
    expect(found, label).toBeDefined();
    found?.click();
    await Promise.resolve();
  });
};
const show = async (shown: Card, View: typeof PlanningBoard = PlanningBoard) => {
  api.fetchCards.mockResolvedValue([shown]);
  await act(async () => {
    root.render(<View reloadSignal={0} />);
    await Promise.resolve();
  });
};

describe("stopping a running stage from the card", () => {
  it("asks first, then stops exactly that attempt", async () => {
    answer = { outcome: "stopped", reason: null };
    await show(card("test", { status: "dispatched" }));

    await click("Stop test");
    await click("Keep running");
    expect(sent).toEqual([]);

    await click("Stop test");
    await click("Confirm stop");
    expect(sent).toEqual([
      {
        url: "/api/cards/FCT-42/actions/stop",
        body: { stage: "test", run_id: "run-1", expected_revision: 3, repository_id: null },
      },
    ]);
    await vi.waitFor(() => {
      expect(text()).toContain("FCT-42: test stopped");
    });
    expect(api.fetchCards).toHaveBeenCalledTimes(2);
  });

  it.each([
    [
      { outcome: "refused", reason: "upstream_refused", detail: "The verify Job has not ended" },
      "FCT-42: test was not stopped: The verify Job has not ended",
    ],
    [
      { outcome: "stop_accepted", reason: "upstream_not_running" },
      "FCT-42: stop of test is not confirmed: the factory says it has no running task",
    ],
  ])("shows an answer that is not a stop: %o", async (reply, line) => {
    answer = reply;
    await show(card("test", { status: "dispatched" }));
    await click("Stop test");
    await click("Confirm stop");
    await vi.waitFor(() => {
      expect(text()).toContain(line);
    });
    expect(text()).not.toContain("test stopped");
  });

  it.each([
    ["test", "done"],
    ["test", "queued"],
  ] as const)("offers no stop for %s %s", async (stage, status) => {
    await show(card(stage, { status }));
    expect(text()).toContain("FCT-42");
    expect(button(`Stop ${stage}`)).toBeUndefined();
  });

  it.each([
    ["plan", "dispatched"],
    ["plan", "stopping"],
    ["code", "dispatched"],
    ["test", "stopping"],
  ] as const)("offers a stop for %s %s", async (stage, status) => {
    await show(card(stage, { status }));
    expect(button(`Stop ${stage}`)).toBeDefined();
  });

  it("offers the same stop in the Backlog view", async () => {
    await show(card("test", { status: "dispatched" }), BacklogView);
    await click("Stop test");
    await click("Confirm stop");
    expect(sent.map((s) => s.url)).toEqual(["/api/cards/FCT-42/actions/stop"]);
  });

  it("shows why a stop request failed", async () => {
    answer = { detail: "not allowed to stop" };
    httpStatus = 403;
    await show(card("test", { status: "dispatched" }));
    await click("Stop test");
    await click("Confirm stop");
    await vi.waitFor(() => {
      expect(text()).toContain("not allowed to stop");
    });
  });

  it("warns before the confirm that the stage may need to be run again", async () => {
    await show(card("test", { status: "dispatched" }));
    expect(text()).not.toContain("may need to be run again");
    await click("Stop test");
    const hint = button("Confirm stop")?.getAttribute("aria-describedby") ?? "";
    expect(dom.window.document.getElementById(hint)?.textContent).toContain(
      "may need to be run again",
    );
  });

  it("warns that stopping a plan discards the session", async () => {
    await show(card("plan", { status: "dispatched" }));
    await click("Stop plan");
    expect(text()).toContain("session is discarded");
  });

  it("says so when the factory refuses without a reason", async () => {
    answer = { outcome: "refused", reason: "upstream_refused" };
    await show(card("test", { status: "dispatched" }));
    await click("Stop test");
    await click("Confirm stop");
    await vi.waitFor(() => {
      expect(text()).toContain("test was not stopped: the factory refused and gave no reason");
    });
  });

  it("sends a null repository when the run names none", async () => {
    answer = { outcome: "stopped", reason: null };
    await show(card("test", { status: "dispatched", repository_id: undefined }));
    await click("Stop test");
    await click("Confirm stop");
    expect(sent[0]?.body).toHaveProperty("repository_id", null);
  });

  it("sends nothing for a run without a revision", async () => {
    await show(card("test", { status: "dispatched", revision: undefined }));
    await click("Stop test");
    await click("Confirm stop");
    expect(sent).toEqual([]);
  });

  it("offers no stop for a run without a run_id", async () => {
    await show(card("test", { status: "dispatched", run_id: undefined }));
    expect(text()).toContain("FCT-42");
    expect(button("Stop test")).toBeUndefined();
  });

  it("drops the old notice when the next stop request fails", async () => {
    answer = { outcome: "stop_accepted", reason: "upstream_unconfirmed" };
    await show(card("test", { status: "dispatched" }));
    await click("Stop test");
    await click("Confirm stop");
    await vi.waitFor(() => {
      expect(text()).toContain("is not confirmed");
    });
    answer = { detail: "not allowed to stop" };
    httpStatus = 403;
    await click("Stop test");
    await click("Confirm stop");
    await vi.waitFor(() => {
      expect(text()).toContain("not allowed to stop");
    });
    expect(text()).not.toContain("is not confirmed");
  });

  it("drops the old error when the next stop is answered", async () => {
    answer = { detail: "not allowed to stop" };
    httpStatus = 403;
    await show(card("test", { status: "dispatched" }));
    await click("Stop test");
    await click("Confirm stop");
    await vi.waitFor(() => {
      expect(text()).toContain("not allowed to stop");
    });
    // The re-read after the stop never ends, so only the stop itself can clear it.
    api.fetchCards.mockReturnValue(new Promise(() => undefined));
    answer = { outcome: "stopped", reason: null };
    httpStatus = 200;
    await click("Stop test");
    await click("Confirm stop");
    await vi.waitFor(() => {
      expect(text()).toContain("test stopped");
    });
    expect(text()).not.toContain("not allowed to stop");
  });

  const actions = (run_id: string, busy: boolean) => {
    act(() => {
      root.render(
        <CardStageActions
          card={card("test", { status: "dispatched", run_id })}
          busy={busy}
          onStage={async () => {}}
          onStop={() => Promise.resolve()}
        />,
      );
    });
  };

  it("cannot be pressed or confirmed while the card is busy", async () => {
    actions("run-1", true);
    expect((button("Stop test") as HTMLButtonElement).disabled).toBe(true);
    actions("run-1", false);
    await click("Stop test");
    actions("run-1", true);
    expect((button("Confirm stop") as HTMLButtonElement).disabled).toBe(true);
  });

  it("asks again when another attempt replaces the run", async () => {
    actions("run-1", false);
    await click("Stop test");
    actions("run-2", false);
    expect(button("Confirm stop")).toBeUndefined();
  });

  it("cannot be pressed again while the stop is being sent", async () => {
    vi.stubGlobal("fetch", () => new Promise<Response>(() => undefined));
    await show(card("test", { status: "dispatched" }));
    await click("Stop test");
    await click("Confirm stop");
    expect((button("Stop test") as HTMLButtonElement).disabled).toBe(true);
  });

  // #696: a person can end a stop the factory did not confirm.
  it.each([{ status: "stopping" }, { status: "stopped", ended: "completed" }] as const)(
    "marks a %o test ended, asked twice",
    async (run) => {
      await show(card("test", run));
      await click("Mark test ended");
      expect(sent).toEqual([]);
      await click("Confirm ended");
      expect(sent.map((s) => s.body)).toEqual([
        {
          stage: "test",
          run_id: "run-1",
          expected_revision: 3,
          repository_id: null,
          mark_ended: true,
        },
      ]);
    },
  );

  it.each([
    ["test", { status: "stopped" }],
    ["code", { status: "stopping" }],
    ["plan", { status: "stopped", ended: "completed" }],
  ] as const)("offers no mark for a %s run %o", async (stage, run) => {
    await show(card(stage, run));
    expect(text()).not.toContain(`Mark ${stage} ended`);
  });

  it("warns that a marked run may still go on", async () => {
    await show(card("test", { status: "stopping" }));
    await click("Mark test ended");
    expect(text()).toContain("The factory did not confirm the end; the run may still go on.");
  });

  it.each([
    [{ detail: "marked ended, not confirmed" }, "FCT-42: test marked ended, not confirmed"],
    [{}, "FCT-42: test stopped"],
  ])("tells a mark from a confirmed stop in the notice %o", async (extra, notice) => {
    answer = { outcome: "stopped", reason: null, ...extra };
    await show(card("test", { status: "stopping" }));
    await click("Mark test ended");
    await click("Confirm ended");
    expect(text()).toContain(notice);
  });

  it.each([
    ["stopped", true, true],
    ["stopped", false, false],
    ["done", true, false],
  ] as const)("says on a %s chip if marked %s", async (status, marked_ended, said) => {
    await show(card("test", { status, marked_ended }));
    expect(text()).toContain(`test · ${status}`);
    expect(text().includes("marked ended, not confirmed")).toBe(said);
  });

  it.each([
    ["plan", "dispatched", true],
    ["plan", "done", false],
    ["code", "dispatched", false],
  ] as const)("says on a %s %s chip if it waits for a person", async (stage, status, said) => {
    await show(card(stage, { status, detail: "waits for your approval" }));
    expect(text().includes("waits for your approval")).toBe(said);
  });

  it.each([
    ["dispatched", true],
    ["done", false],
  ] as const)("says on a %s code chip that it waits for an answer", async (status, said) => {
    await show(card("code", { status, waits_for: "waits for you: answer the coder's question" }));
    expect(text().includes("waits for you: answer")).toBe(said);
  });

  it.each(["dispatched", "done", "failed", "stopped"] as const)(
    "says on a %s chip that an earlier snapshot was tested",
    async (status) => {
      await show(card("test", { status, reran: true }));
      expect(text()).toContain(`test · ${status}`);
      expect(text()).toContain("re-ran the earlier snapshot");
    },
  );

  it("says nothing about a snapshot on an ordinary run", async () => {
    await show(card("test", { status: "done" }));
    expect(text()).not.toContain("earlier snapshot");
  });

  it("sends the mark from the backlog view too", async () => {
    await show(card("test", { status: "stopping" }), BacklogView);
    await click("Mark test ended");
    await click("Confirm ended");
    expect(sent.map((s) => s.body)).toMatchObject([{ mark_ended: true }]);
  });

  it("names the reported result before it is taken", async () => {
    await show(card("test", { status: "stopped", ended: "cancelled" }));
    await click("Mark test ended");
    expect(text()).toContain("The factory reported this run as cancelled.");
  });
});
