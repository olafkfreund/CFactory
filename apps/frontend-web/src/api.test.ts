import { afterEach, describe, expect, it, vi } from "vitest";

import {
  approvalBlockReason,
  BillingSummarySchema,
  blockingLenses,
  CopilotSettingsSchema,
  CostRoutingSchema,
  FeedMessageSchema,
  HealthSchema,
  proposeAction,
  ProcessDetailSchema,
  ProjectResolveResponseSchema,
  resolveProject,
  fetchProjects,
  VerificationBlockSchema,
  ServiceStateSchema,
  ServiceStatusSchema,
  TokenTotalsSchema,
  WorkItemSchema,
} from "./api";

// These tests pin the HTTP/WS boundary contract (#114): a representative valid
// payload must parse, and a malformed payload must be rejected at the boundary
// (so a renamed/missing field fails loudly here instead of as `undefined` deep
// in a component). They also document the additive/back-compat tolerances.

describe("HealthSchema", () => {
  it("parses a minimal valid /health payload", () => {
    const parsed = HealthSchema.parse({
      status: "ok",
      service: "cfactory",
      version: "0.1.0",
      upstreams: { pfactory: "online" },
    });
    expect(parsed.status).toBe("ok");
    expect(parsed.upstreams.pfactory).toBe("online");
  });

  it("tolerates additive unknown fields (forward-compat)", () => {
    const parsed = HealthSchema.parse({
      status: "ok",
      service: "cfactory",
      version: "0.1.0",
      upstreams: {},
      a_new_field_added_later: true,
    });
    expect(parsed.service).toBe("cfactory");
  });

  it("rejects a payload missing a required field", () => {
    expect(() =>
      HealthSchema.parse({ status: "ok", service: "cfactory", upstreams: {} }),
    ).toThrow();
  });
});

describe("ServiceStatusSchema", () => {
  it("accepts the optional richer status enum", () => {
    const parsed = ServiceStatusSchema.parse({
      name: "pfactory",
      role: "planner",
      url: "http://pf",
      online: true,
      status: "online",
      detail: null,
    });
    expect(parsed.status).toBe("online");
  });

  it("rejects an out-of-contract status value", () => {
    expect(() =>
      ServiceStatusSchema.parse({
        name: "pfactory",
        role: "planner",
        url: "http://pf",
        online: true,
        status: "weird",
      }),
    ).toThrow();
  });
});

describe("WorkItemSchema", () => {
  const serviceState = { task_id: null, status: null, phase: null };

  it("parses a work item with nested service states and timeline", () => {
    const parsed = WorkItemSchema.parse({
      correlation_key: "abc",
      title: "demo",
      pfactory: { ...serviceState, status: "planned" },
      aifactory: serviceState,
      tfactory: serviceState,
      timeline: [{ service: "pfactory", status: "planned", phase: null, updated_at: "t" }],
    });
    expect(parsed.correlation_key).toBe("abc");
    expect(parsed.pfactory.status).toBe("planned");
    expect(parsed.timeline).toHaveLength(1);
  });

  it("rejects when a required nested service state is malformed", () => {
    expect(() =>
      WorkItemSchema.parse({
        correlation_key: "abc",
        title: null,
        pfactory: { status: null }, // missing task_id + phase
        aifactory: serviceState,
        tfactory: serviceState,
        timeline: [],
      }),
    ).toThrow();
  });
});

describe("TokenTotalsSchema", () => {
  it("parses the totals + by_service + by_work_item shape", () => {
    const parsed = TokenTotalsSchema.parse({
      total: { input_tokens: 1, output_tokens: 2, total_tokens: 3, cost_usd: 0.1 },
      by_service: {
        aifactory: {
          input_tokens: 1,
          output_tokens: 2,
          total_tokens: 3,
          cost_usd: 0.1,
          instrumented: true,
        },
      },
      by_work_item: [{ correlation_key: "k", title: null, total_tokens: 3, cost_usd: 0.1 }],
    });
    expect(parsed.total.total_tokens).toBe(3);
    expect(parsed.by_work_item[0]?.correlation_key).toBe("k");
  });
});

describe("CostRoutingSchema (RFC-0014 #124)", () => {
  it("parses the estimate-vs-actual + routing payload", () => {
    const parsed = CostRoutingSchema.parse({
      correlation_key: "42",
      routing: {
        routing_class: "standard",
        cost_estimate_usd: 2.1,
        cost_ceiling_usd: 5.0,
        budget_mode: "observe",
        runtime: "claude",
        autonomy: "review",
        autonomy_reason: "difficulty medium",
        rationale: "tier=medium floor=sonnet",
        phase_models: { planning: "opus", coding: "sonnet" },
      },
      actual_cost_usd: 2.4,
      actual_total_tokens: 120000,
      actual_by_model: { sonnet: { total_tokens: 120000, cost_usd: 2.4, workers: 1 } },
      estimate_vs_actual: {
        estimate_usd: 2.1,
        ceiling_usd: 5.0,
        actual_usd: 2.4,
        variance_usd: 0.3,
      },
    });
    expect(parsed.routing?.routing_class).toBe("standard");
    expect(parsed.routing?.phase_models?.planning).toBe("opus");
    expect(parsed.estimate_vs_actual.variance_usd).toBe(0.3);
    expect(parsed.actual_by_model.sonnet?.cost_usd).toBe(2.4);
  });

  it("tolerates a legacy task: null routing + null metered estimate", () => {
    const parsed = CostRoutingSchema.parse({
      correlation_key: "99",
      routing: null,
      actual_cost_usd: null,
      actual_total_tokens: 50000,
      actual_by_model: {},
      estimate_vs_actual: {
        estimate_usd: null,
        ceiling_usd: null,
        actual_usd: null,
        variance_usd: null,
      },
    });
    expect(parsed.routing).toBeNull();
    expect(parsed.estimate_vs_actual.estimate_usd).toBeNull();
    expect(parsed.actual_total_tokens).toBe(50000);
  });

  it("rejects a payload missing the estimate_vs_actual block", () => {
    expect(() =>
      CostRoutingSchema.parse({
        correlation_key: "x",
        routing: null,
        actual_cost_usd: null,
        actual_total_tokens: 0,
        actual_by_model: {},
      }),
    ).toThrow();
  });
});

describe("ServiceStateSchema routing in extra (RFC-0014 #124)", () => {
  it("parses a plan slice carrying a routing block under extra", () => {
    const parsed = ServiceStateSchema.parse({
      task_id: "p-1",
      status: "planned",
      phase: "plan",
      extra: { routing: { routing_class: "governed", autonomy: "approval" } },
    });
    expect(parsed.extra?.routing?.routing_class).toBe("governed");
    expect(parsed.extra?.routing?.autonomy).toBe("approval");
  });

  it("leaves extra absent when no routing block is present", () => {
    const parsed = ServiceStateSchema.parse({ task_id: null, status: null, phase: null });
    expect(parsed.extra).toBeUndefined();
  });
});

describe("ServiceStateSchema question in extra (Factory#3906)", () => {
  const base = { task_id: "p1:042", status: "human_review", phase: null };
  const question = {
    id: "q-3f9a1c7e20b4",
    question: "Which one is right?",
    choices: ["UTC", "Local time"],
    needs_approval: false,
    status: "open",
    asked_at: "2026-11-26T10:00:00Z",
    timeout_minutes: 30,
  };

  it("keeps a question in the contract shape", () => {
    const parsed = ServiceStateSchema.parse({
      ...base,
      extra: { reviewReason: "needs_input", question },
    });
    expect(parsed.extra?.question?.id).toBe("q-3f9a1c7e20b4");
  });

  it("drops a malformed question and keeps the rest of the state", () => {
    const parsed = ServiceStateSchema.parse({
      ...base,
      extra: { reviewReason: "needs_input", question: { qid: "q1", question: 7 } },
    });
    expect(parsed.extra?.question).toBeUndefined();
    expect(parsed.extra?.reviewReason).toBe("needs_input");
  });
});

describe("FeedMessageSchema (WS boundary)", () => {
  it("parses a progress frame via the discriminated union", () => {
    const parsed = FeedMessageSchema.parse({
      type: "progress",
      item: {
        correlation_key: "k",
        service: "aifactory",
        phase: "code",
        percent: 50,
        updated_at: "t",
      },
    });
    expect(parsed.type).toBe("progress");
    if (parsed.type === "progress") {
      expect(parsed.item.percent).toBe(50);
    }
  });

  it("rejects an unknown frame type", () => {
    expect(() => FeedMessageSchema.parse({ type: "bogus", item: {} })).toThrow();
  });
});

// #245: the Approve button must be disabled BEFORE the click on a gate-blocked
// plan. Previously the cockpit could not see the review at all, so it rendered
// an enabled button beside a `human_review` badge and the user got a 409.
describe("blockingLenses", () => {
  const review = (over: Record<string, unknown> = {}) => ({
    gates_passed: false,
    threshold: 0.75,
    aggregate_score: 0.94,
    lenses: [
      { lens: "security", score: 0.7, findings: [{ title: "No auth criteria" }] },
      { lens: "clarity", score: 1.0, findings: [] },
    ],
    ...over,
  });

  it("names the lens that blocks, not the ones that pass", () => {
    expect(blockingLenses(review())).toEqual(["security 0.70/0.75"]);
  });

  it("ignores the aggregate — it is recorded for humans, not the test", () => {
    // 0.94 aggregate sits well above the 0.75 threshold and must not clear it.
    expect(blockingLenses(review()).length).toBe(1);
  });

  it("returns nothing when the gates passed", () => {
    expect(blockingLenses(review({ gates_passed: true }))).toEqual([]);
  });

  it("returns nothing when there is no review at all", () => {
    // PFactory does not send it yet: the button must behave exactly as today.
    expect(blockingLenses(undefined)).toEqual([]);
  });

  it("flags a lens that clears the threshold but carries a finding", () => {
    const r = review({
      lenses: [{ lens: "security", score: 0.9, findings: [{ title: "blocking" }] }],
    });
    expect(blockingLenses(r)).toEqual(["security 0.90/0.75"]);
  });
});

// The gate keys off gates_passed, not the lens list — an older PFactory sends
// only the boolean, and "no lens detail" must not read as "not blocked" (#245).
describe("approvalBlockReason", () => {
  it("names the lens when the detail is there", () => {
    expect(
      approvalBlockReason({
        gates_passed: false,
        threshold: 0.75,
        lenses: [{ lens: "security", score: 0.7, findings: [] }],
      }),
    ).toBe("blocked by the plan review — security 0.70/0.75. Reject to send it back.");
  });

  it("still blocks when only the boolean arrived", () => {
    expect(approvalBlockReason({ gates_passed: false })).toBe(
      "blocked by the plan review. Reject to send it back.",
    );
  });

  it("allows approval when the gates passed", () => {
    expect(approvalBlockReason({ gates_passed: true })).toBeNull();
  });

  it("allows approval when there is no review at all", () => {
    expect(approvalBlockReason(undefined)).toBeNull();
  });
});

// #339 / Factory#431. `fetchProcess` goes through `getJson`, which calls
// `schema.parse` and THROWS. So any closed union inside this schema is a
// tripwire: the first payload carrying a stage name this build predates takes
// down the WHOLE process detail, not just the new stage — and `TaskDetail`
// catches that into `{available: false}`, so the drawer renders an empty pane
// with no clue why. A value we have not heard of must degrade to "unknown",
// never take working data with it.
//
// Both stage positions are open, and both have to be: the key of `graphs`, and
// `stage` INSIDE each graph. Opening only the key still throws on the graph
// body, which is the same outage by a different line number.
describe("ProcessDetailSchema stage keys are open (#339)", () => {
  const planGraph = { stage: "plan", nodes: [{ id: "a", label: "AC1" }] };
  const deployGraph = { stage: "deploy", nodes: [{ id: "d", label: "Deploy" }] };

  const withDeploy = {
    available: true,
    correlation_key: "task-1",
    graph: planGraph,
    graphs: { plan: planGraph, deploy: deployGraph },
  };

  it("parses a payload carrying a stage this build has never heard of", () => {
    expect(() => ProcessDetailSchema.parse(withDeploy)).not.toThrow();
  });

  it("keeps the stages it DOES understand rather than dropping the payload", () => {
    const parsed = ProcessDetailSchema.parse(withDeploy);
    expect(parsed.graphs?.plan?.nodes).toHaveLength(1);
    expect(parsed.graph?.stage).toBe("plan");
  });

  it("carries the unrecognised stage through instead of erasing it", () => {
    // Parsing must not silently bin it either — dropping at the schema would
    // hide the fact that a newer producer is talking. It is narrowed at the
    // render site (see TaskFlow.test.tsx), which is where a human sees it.
    const parsed = ProcessDetailSchema.parse(withDeploy);
    expect(parsed.graphs?.deploy?.stage).toBe("deploy");
  });

  it("still rejects a graph that is structurally wrong, not merely unfamiliar", () => {
    // The open key type must not become "accept anything". A node list that is
    // not a list is a real defect and has to keep failing loudly.
    expect(() =>
      ProcessDetailSchema.parse({
        available: true,
        correlation_key: "task-1",
        graphs: { plan: { stage: "plan", nodes: "not-a-list" } },
      }),
    ).toThrow();
  });
});

// #353. Same tripwire as #339 above, one schema over. `by_mode` was keyed by
// BillingModeSchema, and the issue guessed the producer normalised to those five
// members because the enum already carries `unknown`. It does not — checked, not
// assumed: `copilot/tools.py` builds the map with
//     mode = vals.get("billing_mode") or "unknown"
// which passes the UPSTREAM billing_mode through verbatim and only defaults when
// it is ABSENT, and `billing_mode` is `str | None` on the model. So a service
// reporting a new mode puts an unheard-of key straight on the wire.
describe("BillingSummarySchema by_mode keys are open (#353)", () => {
  const withBedrock = {
    modes: ["api"],
    by_mode: {
      api: { total_tokens: 10, cost_usd: 0.5, duration_ms: 100 },
      bedrock: { total_tokens: 7, cost_usd: 0.25, duration_ms: 50 },
    },
    metered_cost_usd: 0.75,
    nonmetered_tokens: 0,
    has_metered: true,
  };

  it("parses a summary carrying a billing mode this build has never heard of", () => {
    expect(() => BillingSummarySchema.parse(withBedrock)).not.toThrow();
  });

  it("keeps the modes it DOES understand rather than dropping the summary", () => {
    const parsed = BillingSummarySchema.parse(withBedrock);
    expect(parsed.by_mode.api?.cost_usd).toBe(0.5);
    expect(parsed.metered_cost_usd).toBe(0.75);
  });

  it("carries the unrecognised mode through instead of erasing it", () => {
    const parsed = BillingSummarySchema.parse(withBedrock);
    expect(parsed.by_mode.bedrock?.total_tokens).toBe(7);
  });
});

describe("CopilotSettingsSchema gateway status", () => {
  it("keeps the gateway flag", () => {
    const parsed = CopilotSettingsSchema.parse({
      provider: "ollama",
      model: "m",
      providers: ["claude", "ollama"],
      gateway: true,
      has_key: true,
      reachable: true,
    });
    expect(parsed.gateway).toBe(true);
  });
});

describe("VerificationBlockSchema", () => {
  // A producer serializing a dataclass emits `reason: null` rather than omitting
  // the key. `.optional()` alone rejects that, and this schema guards the whole
  // board payload — so ONE null reason on ONE item blanked Mission Control with
  // a raw Zod error instead of rendering the other items.
  it("accepts a level whose reason is null", () => {
    const parsed = VerificationBlockSchema.safeParse({
      achieved_level: "VAL-2",
      claim: "unit + api lanes green; browser lane not run",
      levels: [
        { level: "VAL-1", status: "achieved", reason: null },
        { level: "VAL-2", status: "achieved", reason: "8/8 lanes committed" },
      ],
    });
    expect(parsed.success).toBe(true);
  });

  it("still rejects a reason that is neither string nor null", () => {
    const parsed = VerificationBlockSchema.safeParse({
      achieved_level: "VAL-1",
      claim: "x",
      levels: [{ level: "VAL-1", status: "achieved", reason: 42 }],
    });
    expect(parsed.success).toBe(false);
  });
});

describe("proposeAction error mapping (#467)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const reply = (status: number, body: string) =>
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response(body, { status }))),
    );

  it("throws the server detail on 409", async () => {
    reply(
      409,
      JSON.stringify({ detail: "nothing to approve_review for '42': aifactory is 'done'" }),
    );
    await expect(proposeAction("approve_review", "42")).rejects.toThrow(
      "nothing to approve_review for '42': aifactory is 'done'",
    );
  });

  it("falls back when a 409 body has no usable detail", async () => {
    reply(409, "not json");
    await expect(proposeAction("approve_review", "42")).rejects.toThrow(
      "nothing to act on for this item",
    );
  });

  it("keeps the 404 message", async () => {
    reply(404, JSON.stringify({ detail: "no work item for '42'" }));
    await expect(proposeAction("approve_review", "42")).rejects.toThrow(
      "no actionable task for this item",
    );
  });
});

describe("projects API (#52)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const sampleProject = {
    id: "5d78d4b9-35f9-4445-92c1-78f3ff60a494",
    name: "widgets",
    slug: "widgets",
    repository_ids: [1, 2],
    repo_paths: ["acme/other", "acme/widgets"],
    created_at: "2026-01-01",
    archived: true,
    repositories: [{ repository_id: 2, path: "acme/widgets", provider: "github", primary: true }],
    repository_issues: [{ path: "acme/missing", provider: "github", reason: "connect_required" }],
  };

  it("parses resolve responses", () => {
    expect(ProjectResolveResponseSchema.parse({ project: sampleProject })).toEqual({
      project: sampleProject,
    });
    expect(ProjectResolveResponseSchema.parse({ error: "unknown" })).toEqual({
      error: "unknown",
    });
    expect(ProjectResolveResponseSchema.parse({ error: "ambiguous" })).toEqual({
      error: "ambiguous",
    });
    expect(() => ProjectResolveResponseSchema.parse({ error: "other" })).toThrow();
  });

  it("calls the tenant projects and resolve endpoints", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify([sampleProject]), { status: 200 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ project: sampleProject }), { status: 200 }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchProjects("acme")).resolves.toEqual([sampleProject]);
    expect(fetchMock).toHaveBeenCalledWith("/api/tenants/acme/projects");

    await expect(resolveProject("acme", "acme/widgets")).resolves.toEqual({
      project: sampleProject,
    });
    expect(fetchMock).toHaveBeenCalledWith("/api/tenants/acme/projects/resolve?ref=acme%2Fwidgets");
  });
});
