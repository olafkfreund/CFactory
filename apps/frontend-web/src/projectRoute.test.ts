import type { Card } from "./api";
import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { describe, expect, it, vi } from "vitest";
import { CardSchema, WorkItemSchema } from "./api";
import BacklogView from "./BacklogView";
import { issueCardRepository } from "./cards";
import PlanningBoard from "./PlanningBoard";
import type { CockpitProject } from "./projectRoute";
import {
  buildCockpitPath,
  filterCardsForProject,
  filterWorkItemsForProject,
  parseCockpitRoute,
  isStrayCard,
} from "./projectRoute";
import { initialRouteState } from "./useDashboard";
import { GitConnectionsSchema } from "./api";

const project = (id: string, name: string, createdAt = "2026-01-01"): CockpitProject => ({
  id,
  name,
  slug: name.toLowerCase(),
  createdAt,
  repositoryIds: [1],
  repoPaths: ["acme/widgets"],
});

describe("project routes", () => {
  it("parses and builds cross-project and project paths", () => {
    expect(parseCockpitRoute("/")).toEqual({ kind: "all", view: "overview", canonical: "/" });
    expect(parseCockpitRoute("/planning")).toEqual({
      kind: "all",
      view: "planning",
      canonical: "/planning",
    });
    expect(parseCockpitRoute("/projects")).toEqual({ kind: "redirect", to: "/" });
    expect(parseCockpitRoute("/unknown")).toEqual({ kind: "redirect", to: "/" });
    expect(parseCockpitRoute("/p/my%20project")).toEqual({
      kind: "project",
      ref: "my project",
      view: "overview",
      canonicalViewSeg: "",
    });
    expect(parseCockpitRoute("/p/widgets/planning")).toEqual({
      kind: "project",
      ref: "widgets",
      view: "planning",
      canonicalViewSeg: "/planning",
    });
    expect(parseCockpitRoute("/p/widgets/overview")).toEqual({
      kind: "redirect",
      to: "/p/widgets",
    });
    expect(parseCockpitRoute("/p/widgets/nope")).toEqual({ kind: "redirect", to: "/p/widgets" });
    expect(buildCockpitPath(null, "overview")).toBe("/");
    expect(buildCockpitPath(null, "needs")).toBe("/needs");
    expect(buildCockpitPath("my project", "planning")).toBe("/p/my%20project/planning");
  });
});

describe("project filters", () => {
  const active = project("uuid", "Widgets");
  const cards = [
    CardSchema.parse({
      card_key: "one",
      tenant_id: "default",
      title: "One",
      acceptance_criteria: [],
      status: "ready",
      priority: 1,
      tier: null,
      assignee: null,
      milestone: null,
      correlation_key: "task-one",
      repository_id: 1,
      created_at: "2026-01-01",
      updated_at: "2026-01-01",
    }),
    CardSchema.parse({
      card_key: "two",
      tenant_id: "default",
      title: "Two",
      acceptance_criteria: [],
      status: "ready",
      priority: 1,
      tier: null,
      assignee: null,
      milestone: null,
      correlation_key: "task-two",
      repository_id: 2,
      created_at: "2026-01-01",
      updated_at: "2026-01-01",
    }),
    CardSchema.parse({
      card_key: "default",
      tenant_id: "default",
      title: "Default",
      acceptance_criteria: [],
      status: "ready",
      priority: 1,
      tier: null,
      assignee: null,
      milestone: null,
      correlation_key: "task-default",
      created_at: "2026-01-01",
      updated_at: "2026-01-01",
    }),
  ];
  const item = (key: string, repo: string | null = null) =>
    WorkItemSchema.parse({
      correlation_key: key,
      title: null,
      timeline: [],
      pfactory: { task_id: null, status: null, phase: null, repo },
      aifactory: { task_id: null, status: null, phase: null },
      tfactory: { task_id: null, status: null, phase: null },
    });

  it("matches effective card repository and service repo or card correlation", () => {
    expect(filterCardsForProject(cards, active, 1).map((card) => card.card_key)).toEqual([
      "one",
      "default",
    ]);
    expect(filterCardsForProject(cards, active, null).map((card) => card.card_key)).toEqual([
      "one",
    ]);
    expect(filterCardsForProject(cards, null, 1)).toBe(cards);
    const items = [
      item("task-one"),
      item("task-two"),
      item("external", "ACME/WIDGETS"),
      item("unmatched"),
    ];
    expect(
      filterWorkItemsForProject(items, active, cards, [active], 1).map(
        (work) => work.correlation_key,
      ),
    ).toEqual(["task-one", "external"]);
    expect(filterWorkItemsForProject(items, null, [], [], null)).toBe(items);
    const beta = { ...active, id: "beta", repositoryIds: [2], repoPaths: ["acme/other"] };
    const conflicting = [item("task-two", "acme/widgets"), item("unknown", "acme/widgets")];
    expect(
      filterWorkItemsForProject(conflicting, active, cards, [active, beta], 1).map(
        (w) => w.correlation_key,
      ),
    ).toEqual(["unknown"]);
    expect(
      filterWorkItemsForProject(conflicting, beta, cards, [active, beta], 1).map(
        (w) => w.correlation_key,
      ),
    ).toEqual(["task-two"]);
    expect(
      filterWorkItemsForProject(
        [item("unknown", "acme/widgets")],
        active,
        [],
        [active, { ...beta, repoPaths: ["acme/widgets"] }],
        1,
      ),
    ).toEqual([]);
    expect(
      filterWorkItemsForProject(
        [item("task-one", "acme/widgets")],
        active,
        [cards[0]!, { ...cards[0]!, repository_id: 2 }],
        [active, beta],
        1,
      ),
    ).toEqual([]);
  });

  it("initialises route state and renders project-scoped planning views", () => {
    expect(initialRouteState("/")).toEqual({
      view: "overview",
      projectRef: null,
      redirectTo: null,
    });
    expect(initialRouteState("/projects")).toEqual({
      view: "overview",
      projectRef: null,
      redirectTo: "/",
    });
    expect(initialRouteState("/p/uuid/planning")).toEqual({
      view: "planning",
      projectRef: "uuid",
      redirectTo: null,
    });
    expect(initialRouteState("/p/uuid/unknown")).toEqual({
      view: "overview",
      projectRef: "uuid",
      redirectTo: "/p/uuid",
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.resolve(new Response(JSON.stringify({ cards }), { status: 200 }))),
    );
    const backlogHtml = renderToStaticMarkup(
      createElement(BacklogView, {
        reloadSignal: 0,
        project: active,
        defaultRepositoryId: 1,
      }),
    );
    expect(backlogHtml).toContain("Backlog");

    const planningHtml = renderToStaticMarkup(
      createElement(PlanningBoard, {
        reloadSignal: 0,
        project: active,
        defaultRepositoryId: 1,
      }),
    );
    expect(planningHtml).toContain("Planning board");
    vi.unstubAllGlobals();
  });
});

describe("cards without a repository (#743)", () => {
  const repo = (id: number, path: string) => ({
    id,
    connection_id: 1,
    tenant_id: "default",
    project: path,
    is_default: id === 1,
    aifactory_project_id: id === 1 ? "alpha" : "beta",
  });
  const connections = GitConnectionsSchema.parse({
    default_repository_id: 1,
    connections: [
      {
        id: 1,
        tenant_id: "default",
        provider: "github",
        base_url: "https://github.com",
        label: "github",
        status: "configured",
        repositories: [repo(1, "acme/widgets"), repo(2, "acme/gadgets")],
      },
    ],
  });
  const alpha = project("alpha", "Alpha");
  const beta = { ...project("beta", "Beta"), repositoryIds: [2] };
  // The server stamps the default repository's project on a card it cannot place.
  const card = (card_key: string, issue_ref: string | null) =>
    CardSchema.parse({
      card_key,
      tenant_id: "default",
      title: card_key,
      acceptance_criteria: [],
      status: "ready",
      priority: 1,
      tier: null,
      assignee: null,
      milestone: null,
      correlation_key: `task-${card_key}`,
      issue_ref,
      repository_id: null,
      project_id: "alpha",
      created_at: "2026-01-01",
      updated_at: "2026-01-01",
    });
  const cards = [
    card("stray", "acme/website#1"),
    card("elsewhere", "Acme/Gadgets#2"),
    card("hand", null),
  ];
  const keys = (on: CockpitProject | null) =>
    filterCardsForProject(cards, on, 1, connections).map((c) => c.card_key);

  it("prefers the exact-case path over the default, as the server does", () => {
    const twins = {
      ...connections,
      connections: connections.connections.map((c) => ({
        ...c,
        repositories: c.repositories.map((r) =>
          r.id === 2 ? { ...r, project: "Acme/Widgets" } : r,
        ),
      })),
    };
    expect(issueCardRepository(twins, card("twin", "Acme/Widgets#3"))?.id).toBe(2);
    expect(issueCardRepository(twins, card("loose", "ACME/widgets#4"))?.id).toBe(1);
  });

  it("shows a card only on the board of its issue's repository", () => {
    expect(keys(alpha)).toEqual(["hand"]);
    expect(keys(beta)).toEqual(["elsewhere"]);
    expect(keys(null)).toEqual(["stray", "elsewhere", "hand"]);
  });

  it("does not attribute a stray card's work item to the default project", () => {
    const items = cards.map((c) =>
      WorkItemSchema.parse({
        correlation_key: c.correlation_key,
        title: null,
        timeline: [],
        pfactory: { task_id: null, status: null, phase: null },
        aifactory: { task_id: null, status: null, phase: null },
        tfactory: { task_id: null, status: null, phase: null },
      }),
    );
    const on = (p: CockpitProject) =>
      filterWorkItemsForProject(items, p, cards, [alpha, beta], 1, connections).map(
        (i) => i.correlation_key,
      );
    expect(on(alpha)).toEqual(["task-hand"]);
    expect(on(beta)).toEqual(["task-elsewhere"]);
  });

  const stored = (issue_ref: string, patch: object) => ({ ...card("c", issue_ref), ...patch });
  const onBoard = (c: Card, on: CockpitProject, known = connections) =>
    filterCardsForProject([c], on, 1, known).length === 1;
  const bound = (second: object) =>
    GitConnectionsSchema.parse({
      default_repository_id: 1,
      connections: [
        {
          ...connections.connections[0],
          repositories: [
            repo(1, "acme/widgets"),
            { ...repo(2, "acme/gadgets"), ...second },
          ],
        },
      ],
    });

  it("keeps a card on its project when the project does not list the repository", () => {
    // A registry project can leave a bound repository out of repository_ids.
    const gamma = { ...project("gamma", "Gamma"), repositoryIds: [] };
    const known = bound({ aifactory_project_id: "gamma" });
    expect(onBoard(stored("acme/gadgets#1", { project_id: "gamma" }), gamma, known)).toBe(true);
    expect(onBoard(stored("acme/gadgets#1", {}), gamma, known)).toBe(true);
    expect(onBoard(stored("acme/gadgets#1", {}), alpha, known)).toBe(false);
  });

  it("keeps a card stamped for a project other than the default's", () => {
    // Its repository may be registered but hidden from this user.
    const hidden = stored("acme/secret#1", { project_id: "beta" });
    const known = bound({ aifactory_project_id: "beta" });
    expect(onBoard(hidden, beta, known)).toBe(true);
    expect(onBoard(hidden, alpha, known)).toBe(false);
    expect(isStrayCard(hidden, known)).toBe(false);
    expect(isStrayCard(stored("acme/secret#1", {}), known)).toBe(true);
  });

  it("never calls a card stray for a user with limited access", () => {
    // The default is visible; the issue's repository may be one of the hidden ones.
    const limited = GitConnectionsSchema.parse({ ...connections, restricted: true });
    const hidden = stored("acme/secret#1", { project_id: "alpha" });
    expect(isStrayCard(hidden, limited)).toBe(false);
    expect(onBoard(hidden, alpha, limited)).toBe(true);
  });

  it("places a pinned card as before and gives it no stray mark", () => {
    const pinned = stored("acme/gadgets#1", { repository_id: 1 });
    expect(onBoard(pinned, alpha)).toBe(true);
    expect(isStrayCard(pinned, connections)).toBe(false);
    expect(isStrayCard({ ...pinned, issue_ref: "acme/website#1" }, connections)).toBe(false);
  });

  it("lets the item's own repository decide for a stray card", () => {
    const item = WorkItemSchema.parse({
      correlation_key: "task-stray",
      title: null,
      timeline: [],
      pfactory: { task_id: null, status: null, phase: null, repo: "acme/gadgets" },
      aifactory: { task_id: null, status: null, phase: null },
      tfactory: { task_id: null, status: null, phase: null },
    });
    const listed = { ...beta, repoPaths: ["acme/gadgets"] };
    expect(
      filterWorkItemsForProject([item], listed, cards, [alpha, listed], 1, connections),
    ).toHaveLength(1);
  });

  it("gives a path held by two repositories to the default", () => {
    const known = bound({ project: "acme/widgets" });
    const twice = GitConnectionsSchema.parse({
      ...known,
      connections: [
        { ...known.connections[0], repositories: [...known.connections[0]!.repositories].reverse() },
      ],
    });
    expect(onBoard(stored("acme/widgets#1", { project_id: "beta" }), alpha, twice)).toBe(true);
  });
});
