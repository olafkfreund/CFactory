import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { JSDOM } from "jsdom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CardSchema, GitConnectionsSchema, TenantProjectSchema, WorkItemSchema } from "./api";
import type { Card, GitConnections, TenantProject, WorkItem } from "./api";
import { useDashboard } from "./useDashboard";
import ProjectBreadcrumb from "./ProjectBreadcrumb";
import PortalSwitcher from "./PortalSwitcher";
import BacklogView from "./BacklogView";
import PlanningBoard from "./PlanningBoard";
import CommandPalette from "./CommandPalette";
import App from "./App";
import GitConnectionsPanel from "./GitConnectionsPanel";
import { catalogProjects } from "./projectRoute";

const api = vi.hoisted(() => ({
  fetchWorkItems: vi.fn(),
  fetchCards: vi.fn(),
  fetchPendingIssueStates: vi.fn(),
  confirmIssueState: vi.fn(),
  patchCard: vi.fn(),
  runCardStage: vi.fn(),
  fetchSettings: vi.fn(),
  fetchGitConnections: vi.fn(),
  fetchGitCapabilities: vi.fn(),
  fetchProjects: vi.fn(),
  resolveProject: vi.fn(),
  updateGitRepository: vi.fn(),
  fetchProgress: vi.fn(),
  fetchHealth: vi.fn(),
  fetchCardSyncState: vi.fn(),
  createCard: vi.fn(),
  searchWorkItems: vi.fn(),
  openFeed: vi.fn(),
  refresh: vi.fn(),
  fetchLiveAgents: vi.fn(),
  proposeAction: vi.fn(),
}));
vi.mock("./api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./api")>()),
  ...api,
}));
vi.mock("./LiveAgents", () => ({
  default: ({ onOpenConsole }: { onOpenConsole?: (agent: unknown) => void }) => (
    <button
      onClick={() =>
        onOpenConsole?.({
          correlation_key: "alpha-task",
          ws_path: "/console",
          title: "Alpha agent",
          phase: null,
        })
      }
    >
      Live agent console
    </button>
  ),
  AgentTerminal: () => null,
}));

const connections: GitConnections = GitConnectionsSchema.parse({
  default_repository_id: 1,
  connections: [
    {
      id: 1,
      tenant_id: "default",
      provider: "github",
      base_url: "https://github.com",
      label: "github",
      status: "configured",
      repositories: [
        {
          id: 1,
          connection_id: 1,
          tenant_id: "default",
          project: "acme/alpha",
          aifactory_project_id: "alpha",
        },
        {
          id: 2,
          connection_id: 1,
          tenant_id: "default",
          project: "acme/beta",
          aifactory_project_id: "beta",
        },
      ],
    },
  ],
});
const projects = ([
  ["alpha", "Server Alpha"],
  ["beta", "Server Beta"],
] as const).map(([id, name], index) =>
  TenantProjectSchema.parse({
    id,
    slug: id,
    name,
    created_at: "",
    repository_ids: [index + 1],
    repo_paths: [`acme/${id}`],
  }),
);
const unconnected = TenantProjectSchema.parse({
  id: "registry-id",
  slug: "registry-only",
  name: "Registry Only",
  created_at: "",
  repository_ids: [],
  repo_paths: [],
  registry: true,
  connect_required: true,
  repositories: [],
  repository_issues: [
    { path: "mount/acme/widgets", provider: "gitlab", reason: "unsupported_mount_prefix" },
    { path: "acme/missing", provider: "github", reason: "connect_required" },
  ],
});
const card = (key: string, repo: number): Card =>
  CardSchema.parse({
    card_key: key,
    tenant_id: "default",
    title: key,
    acceptance_criteria: [],
    status: "ready",
    priority: 1,
    tier: null,
    assignee: null,
    milestone: null,
    correlation_key: key,
    repository_id: repo,
    created_at: "2026-01-01",
    updated_at: "2026-01-01",
  });
const work = (key: string, repo: string, status: string | null = null): WorkItem =>
  WorkItemSchema.parse({
    correlation_key: key,
    title: key,
    timeline: [],
    pfactory: { task_id: null, status, phase: null, repo },
    aifactory: { task_id: null, status: null, phase: null },
    tfactory: { task_id: null, status: null, phase: null },
  });
let dom: JSDOM;
let root: Root;
let host: HTMLDivElement;
let feed: ((message: unknown) => void) | undefined;
function must<T>(value: T | null | undefined): T {
  if (value == null) throw new Error("missing test element");
  return value;
}
const mount = async (node: React.ReactNode) => {
  await act(async () => {
    root.render(node);
    await Promise.resolve();
  });
};
const choose = async (selector: string, value: string) => {
  const select = must(host.querySelector<HTMLSelectElement>(selector));
  await act(async () => {
    select.value = value;
    select.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    await Promise.resolve();
  });
};
const click = async (node: Element) => {
  await act(async () => {
    node.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
    await Promise.resolve();
  });
};

beforeEach(() => {
  dom = new JSDOM("<!doctype html><div id='root'></div>", { url: "https://cockpit.test/" });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    Node: dom.window.Node,
    Event: dom.window.Event,
    HTMLElement: dom.window.HTMLElement,
    IS_REACT_ACT_ENVIRONMENT: true,
    requestAnimationFrame: (callback: FrameRequestCallback) =>
      dom.window.setTimeout(() => {
        callback(performance.now());
      }, 0),
    cancelAnimationFrame: (id: number) => {
      dom.window.clearTimeout(id);
    },
  });
  dom.window.HTMLElement.prototype.scrollIntoView = () => undefined;
  Object.assign(dom.window.HTMLElement.prototype, {
    attachEvent: () => undefined,
    detachEvent: () => undefined,
  });
  host = dom.window.document.querySelector("#root") as HTMLDivElement;
  root = createRoot(host);
  feed = undefined;
  api.fetchWorkItems.mockResolvedValue([
    work("alpha-task", "acme/alpha"),
    work("beta-task", "acme/beta"),
  ]);
  api.fetchCards.mockResolvedValue([card("alpha-task", 1), card("beta-task", 2)]);
  api.fetchPendingIssueStates.mockResolvedValue([]);
  api.patchCard.mockImplementation((key: string, patch: object) =>
    Promise.resolve({ ...card(key, 1), ...patch }),
  );
  api.fetchSettings.mockResolvedValue({ tenant: "default" });
  api.fetchGitConnections.mockResolvedValue(connections);
  api.fetchGitCapabilities.mockResolvedValue({ capabilities: [] });
  api.fetchProjects.mockResolvedValue(projects);
  api.resolveProject.mockImplementation((_tenant: string, ref: string) => {
    const lower = ref.toLowerCase();
    const match = projects.find(
      (p) =>
        p.slug.toLowerCase() === lower ||
        p.id.toLowerCase() === lower ||
        p.repo_paths.some((r) => r.replace("/", "-").toLowerCase() === lower),
    );
    return Promise.resolve(match ? { project: match } : { error: "unknown" as const });
  });
  api.updateGitRepository.mockResolvedValue(undefined);
  api.fetchProgress.mockResolvedValue([]);
  api.fetchHealth.mockResolvedValue({ upstreams: {} });
  api.fetchCardSyncState.mockResolvedValue({
    now: "2026-01-01",
    poll: { enabled: true, interval_seconds: 300, live: true },
    repositories: [
      {
        repository_id: 1,
        project: "acme/alpha",
        is_default: true,
        last_polled_at: null,
        watermark_at: null,
        stale: true,
      },
      {
        repository_id: 2,
        project: "acme/beta",
        is_default: false,
        last_polled_at: "2026-01-01",
        watermark_at: null,
        stale: false,
      },
    ],
  });
  api.openFeed.mockImplementation((onMessage: (message: unknown) => void) => {
    feed = onMessage;
    return { close: () => undefined };
  });
  api.refresh.mockResolvedValue(undefined);
  api.fetchLiveAgents.mockResolvedValue({ rmux_enabled: true, agents: [] });
  api.createCard.mockResolvedValue(card("new", 2));
});
afterEach(async () => {
  await act(async () => {
    root.unmount();
    await Promise.resolve();
  });
  dom.window.close();
  vi.clearAllMocks();
});

function RouteProbe() {
  const d = useDashboard();
  return (
    <main>
      <span data-testid="path">
        {d.projectRef ?? "all"}:{d.view}
      </span>
      <span data-testid="active-name">{d.activeProject?.name ?? "none"}</span>
      <span data-testid="items">{d.items.map((item) => item.correlation_key).join(",")}</span>
      <span data-testid="pins">{d.pins.map((pin) => pin.key).join(",")}</span>
      <span data-testid="toasts">{d.toasts.map((toast) => toast.ev.key).join(",")}</span>
      <span data-testid="alarm">{d.alarm?.stage ?? "none"}</span>
      <span data-testid="error">{d.connectionsError ?? "none"}</span>
      <button
        onClick={() => {
          d.setProjectSlug(null);
        }}
      >
        All projects
      </button>
    </main>
  );
}

describe("mounted project routes", () => {
  it.each(["unavailable", "pending"] as const)(
    "installs the catalog and resolves a scoped route with Git connections %s",
    async (status) => {
      if (status === "unavailable") {
        api.fetchGitConnections.mockRejectedValue(new Error("connections unavailable"));
      } else {
        api.fetchGitConnections.mockReturnValue(new Promise<GitConnections>(() => {}));
      }
      dom.window.history.replaceState({}, "", "/p/alpha/backlog");
      await mount(<App />);
      expect(api.resolveProject).toHaveBeenCalledWith("default", "alpha");
      await click(must([...host.querySelectorAll("button")].find((b) => b.textContent.includes("New card"))));
      expect(host.querySelector<HTMLSelectElement>(".card-form select")?.value).toBe("alpha");
      await click(must(host.querySelector(".f-project-switcher__trigger")));
      expect(
        [...host.querySelectorAll('[role="option"]')].map((option) => option.textContent),
      ).toContain("Server Beta");
    },
  );

  it("loads each project's cards and follows popstate back and forward", async () => {
    dom.window.history.replaceState({}, "", "/p/alpha/planning");
    await mount(<RouteProbe />);
    expect(host.querySelector('[data-testid="items"]')?.textContent).toBe("alpha-task");
    dom.window.history.pushState({}, "", "/p/beta/planning");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(host.querySelector('[data-testid="items"]')?.textContent).toBe("beta-task");
    dom.window.history.replaceState({}, "", "/p/alpha/planning");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(host.querySelector('[data-testid="items"]')?.textContent).toBe("alpha-task");
  });

  it("moves fleet-wide tabs out of project URLs", async () => {
    dom.window.history.replaceState({}, "", "/p/alpha/tokens");
    await mount(<RouteProbe />);
    expect(dom.window.location.pathname).toBe("/tokens");
    expect(host.querySelector('[data-testid="path"]')?.textContent).toBe("all:tokens");
  });

  it("keeps project settings scoped and routes preferences separately", async () => {
    dom.window.history.replaceState({}, "", "/p/alpha/settings");
    await mount(<App />);
    expect(dom.window.location.pathname).toBe("/p/alpha/settings");
    expect(host.textContent).toContain("Project Settings");
    expect(host.textContent).toContain("acme/alpha");
    expect(host.textContent).not.toContain("Copilot model");
    dom.window.history.pushState({}, "", "/preferences");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(host.querySelector("h1")?.textContent).toBe("Preferences");
    expect(host.querySelector('[aria-label="Colour theme"]')).not.toBeNull();
  });

  it("keeps another project's live failure out of pins and alarm", async () => {
    dom.window.history.replaceState({}, "", "/p/alpha");
    await mount(<RouteProbe />);
    await act(async () => {
      feed?.({ type: "workitem", item: work("beta-task", "acme/beta", "failed") });
      await Promise.resolve();
    });
    expect(host.querySelector('[data-testid="pins"]')?.textContent).toBe("");
    expect(host.querySelector('[data-testid="toasts"]')?.textContent).toBe("");
    expect(host.querySelector('[data-testid="alarm"]')?.textContent).toBe("none");
  });

  it("sends no notification for a stray card's live failure on the default project (#743)", async () => {
    // The page hides a stray item's pin by itself; only the OS notification relies on the feed filter.
    const sent: string[] = [];
    Object.assign(globalThis, {
      // A plain function, so `new Notification(title)` works.
      Notification: Object.assign(
        function (title: string) {
          sent.push(title);
        },
        { permission: "granted" },
      ),
    });
    api.fetchCards.mockResolvedValue([
      card("alpha-task", 1),
      CardSchema.parse({
        ...card("stray", 1),
        issue_ref: "acme/website#1",
        repository_id: null,
        project_id: "alpha",
      }),
    ]);
    // Seeded as running, so the failures below are news.
    api.fetchWorkItems.mockResolvedValue([
      work("alpha-task", "acme/alpha", "running"),
      work("stray", "acme/website", "running"),
    ]);
    dom.window.history.replaceState({}, "", "/p/alpha");
    await mount(<RouteProbe />);
    await act(async () => {
      feed?.({ type: "workitem", item: work("stray", "acme/website", "failed") });
      feed?.({ type: "workitem", item: work("alpha-task", "acme/alpha", "failed") });
      await Promise.resolve();
    });
    Reflect.deleteProperty(globalThis, "Notification");
    expect(sent).toHaveLength(1);
    expect(sent[0]).toContain("#alpha-task");
  });

  it("keeps card ownership when a stage reports a different repository", async () => {
    api.fetchWorkItems.mockResolvedValueOnce([
      work("alpha-task", "acme/alpha"),
      work("beta-task", "acme/alpha"),
    ]);
    dom.window.history.replaceState({}, "", "/p/alpha");
    await mount(<RouteProbe />);
    expect(host.querySelector('[data-testid="items"]')?.textContent).toBe("alpha-task");
    dom.window.history.pushState({}, "", "/p/beta");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(host.querySelector('[data-testid="items"]')?.textContent).toBe("beta-task");
  });

  it("exposes project fetch failure and retries", async () => {
    api.fetchProjects.mockRejectedValueOnce(new Error("catalog unavailable"));
    dom.window.history.replaceState({}, "", "/p/alpha");
    await mount(<App />);
    expect(host.textContent).toContain("Could not load projects");
    expect(host.textContent).not.toContain("Choose a project");
    await click(
      must([...host.querySelectorAll("button")].find((button) => button.textContent === "Retry")),
    );
    expect(host.textContent).not.toContain("Could not load projects");
    expect(api.refresh).not.toHaveBeenCalled();
    expect(host.querySelector('a[href*="/p/"]')).not.toBeNull();
  });

  it("removes project choices when a catalog reload fails after success", async () => {
    dom.window.history.replaceState({}, "", "/p/alpha");
    await mount(<App />);
    const trigger = must(host.querySelector(".f-project-switcher__trigger"));
    await click(trigger);
    expect(host.querySelectorAll('[role="option"]')).toHaveLength(2);
    await click(trigger);

    api.fetchProjects.mockRejectedValueOnce(new Error("catalog unavailable"));
    await click(must(host.querySelector('button[aria-label="Refresh"]')));
    expect(host.textContent).toContain("Could not load projects");
    await click(trigger);
    expect(host.querySelectorAll('[role="option"]')).toHaveLength(0);
    expect(host.textContent).not.toContain("Server Beta");
  });

  it("offers project choices for an ambiguous alias without linking it to siblings", async () => {
    api.fetchProjects.mockResolvedValueOnce(
      projects.map((project) => ({ ...project, repo_paths: ["acme/shared"] })),
    );
    api.resolveProject.mockResolvedValueOnce({ error: "ambiguous" });
    dom.window.history.replaceState({}, "", "/p/acme-shared");
    await mount(<App />);
    expect(api.resolveProject).toHaveBeenCalledWith("default", "acme-shared");
    expect(host.textContent).toContain("Choose a project");
    expect(host.querySelectorAll(".mc-panel button")).toHaveLength(3);
    expect(host.querySelector('a[href*="/p/"]')).toBeNull();
    await click(
      must(
        [...host.querySelectorAll("button")].find(
          (button) => button.textContent === "All projects",
        ),
      ),
    );
    expect(dom.window.location.pathname).toBe("/");
  });

  it("resolves /p/<ref> through the server for slug, id and alias routes and uses the returned project", async () => {
    const customProject: TenantProject = {
      id: "alpha-id",
      name: "Resolver Only Name",
      slug: "server-only-slug",
      repository_ids: [1],
      repo_paths: ["acme/alpha"],
      created_at: "",
    };
    api.resolveProject.mockResolvedValue({ project: customProject });

    dom.window.history.replaceState({}, "", "/p/alpha/planning");
    await mount(<RouteProbe />);
    expect(api.resolveProject).toHaveBeenCalledWith("default", "alpha");
    expect(dom.window.location.pathname).toBe("/p/server-only-slug/planning");
    expect(host.querySelector('[data-testid="active-name"]')?.textContent).toBe(
      "Resolver Only Name",
    );
    expect(host.querySelector('[data-testid="items"]')?.textContent).toBe("alpha-task");

    dom.window.history.pushState({}, "", "/p/alpha-id/planning");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(api.resolveProject).toHaveBeenCalledWith("default", "alpha-id");
    expect(dom.window.location.pathname).toBe("/p/server-only-slug/planning");
    expect(host.querySelector('[data-testid="active-name"]')?.textContent).toBe(
      "Resolver Only Name",
    );

    dom.window.history.pushState({}, "", "/p/acme-alpha/planning");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(api.resolveProject).toHaveBeenCalledWith("default", "acme-alpha");
    expect(dom.window.location.pathname).toBe("/p/server-only-slug/planning");
    expect(host.querySelector('[data-testid="active-name"]')?.textContent).toBe(
      "Resolver Only Name",
    );
  });

  it("asks the server again when returning to a project after the fleet view", async () => {
    dom.window.history.replaceState({}, "", "/p/alpha/planning");
    await mount(<RouteProbe />);
    const first = api.resolveProject.mock.calls.length;
    expect(first).toBeGreaterThan(0);
    for (const path of ["/planning", "/p/alpha/planning"]) {
      dom.window.history.pushState({}, "", path);
      await act(async () => {
        dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
        await Promise.resolve();
      });
    }
    expect(api.resolveProject.mock.calls.length).toBeGreaterThan(first);
    expect(api.resolveProject).toHaveBeenLastCalledWith("default", "alpha");
  });

  it("ignores a deferred resolve response that arrives after a route change", async () => {
    let resolveAlpha!: (value: { project: TenantProject }) => void;
    api.resolveProject.mockImplementation((_tenant: string, ref: string) => {
      if (ref === "alpha") {
        return new Promise<{ project: TenantProject }>((resolve) => {
          resolveAlpha = resolve;
        });
      }
      return Promise.resolve({ project: must(projects[1]) });
    });

    dom.window.history.replaceState({}, "", "/p/alpha/planning");
    await mount(<RouteProbe />);
    expect(host.querySelector('[data-testid="active-name"]')?.textContent).toBe("none");

    dom.window.history.pushState({}, "", "/p/beta/planning");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(host.querySelector('[data-testid="active-name"]')?.textContent).toBe("Server Beta");
    expect(host.querySelector('[data-testid="items"]')?.textContent).toBe("beta-task");

    await act(async () => {
      resolveAlpha({ project: must(projects[0]) });
      await Promise.resolve();
    });
    expect(dom.window.location.pathname).toBe("/p/beta/planning");
    expect(host.querySelector('[data-testid="active-name"]')?.textContent).toBe("Server Beta");
    expect(host.querySelector('[data-testid="items"]')?.textContent).toBe("beta-task");
  });

  it("does not block another project route after a resolve error on one ref", async () => {
    api.resolveProject.mockImplementation((_tenant: string, ref: string) => {
      if (ref === "broken-ref") {
        return Promise.reject(new Error("resolve explosion"));
      }
      return Promise.resolve({ project: must(projects[1]) });
    });

    dom.window.history.replaceState({}, "", "/p/broken-ref");
    await mount(<App />);
    expect(host.textContent).toContain("Could not load projects");
    expect(host.textContent).toContain("resolve explosion");

    dom.window.history.pushState({}, "", "/p/beta/settings");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(host.textContent).not.toContain("Could not load projects");
    expect(host.textContent).toContain("Project Settings");
    expect(host.textContent).toContain("Server Beta");
  });

  it("keeps only the newest response when catalog loads overlap", async () => {
    let resolveFirst!: (value: TenantProject[]) => void;
    let callCount = 0;
    api.fetchProjects.mockImplementation(() => {
      callCount += 1;
      if (callCount === 1) {
        return new Promise<TenantProject[]>((resolve) => {
          resolveFirst = resolve;
        });
      }
      return Promise.resolve([
        {
          id: "fresh-id",
          name: "Fresh Catalog Project",
          slug: "fresh",
          repository_ids: [1],
          repo_paths: ["acme/alpha"],
          created_at: "",
        },
      ]);
    });

    function CatalogProbe() {
      const d = useDashboard();
      return (
        <div>
          <span data-testid="catalog">{d.projects.map((p) => p.name).join(",")}</span>
          <button
            onClick={() => {
              void d.retryProjects();
            }}
          >
            Reload catalog
          </button>
        </div>
      );
    }

    await mount(<CatalogProbe />);
    await click(must(host.querySelector("button")));
    expect(host.querySelector('[data-testid="catalog"]')?.textContent).toBe(
      "Fresh Catalog Project",
    );

    await act(async () => {
      resolveFirst([
        {
          id: "stale-id",
          name: "Stale Catalog Project",
          slug: "stale",
          repository_ids: [1],
          repo_paths: ["acme/alpha"],
          created_at: "",
        },
      ]);
      await Promise.resolve();
    });
    expect(host.querySelector('[data-testid="catalog"]')?.textContent).toBe(
      "Fresh Catalog Project",
    );
  });

  it("links Meet to <meet url>/p/<slug> for a grouped project and plain Meet URL for a repo: project", async () => {
    const repoProject: TenantProject = {
      id: "repo:3",
      name: "acme/free",
      slug: "acme-free",
      repository_ids: [3],
      repo_paths: ["acme/free"],
      created_at: "",
    };
    const allProjects = [...projects, repoProject];
    api.fetchProjects.mockResolvedValue(allProjects);
    api.resolveProject.mockImplementation((_tenant: string, ref: string) => {
      const match = allProjects.find((p) => p.slug === ref || p.id === ref);
      return Promise.resolve(match ? { project: match } : { error: "unknown" as const });
    });
    dom.window.history.replaceState({}, "", "/p/alpha/settings");
    await mount(<App />);
    expect(host.textContent).toContain("Server Alpha");
    const groupedMeet = must(
      [...host.querySelectorAll<HTMLAnchorElement>(".f-portal-switcher__item")].find((el) =>
        el.textContent.includes("Meet"),
      ),
    );
    expect(groupedMeet.getAttribute("href")).toBe("https://rfactory.freundcloud.org.uk/p/alpha");

    dom.window.history.pushState({}, "", "/p/acme-free/settings");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(host.textContent).toContain("Project Settings");
    expect(host.textContent).toContain("acme/free");
    const repoMeet = must(
      [...host.querySelectorAll<HTMLAnchorElement>(".f-portal-switcher__item")].find((el) =>
        el.textContent.includes("Meet"),
      ),
    );
    expect(repoMeet.getAttribute("href")).toBe("https://rfactory.freundcloud.org.uk");
  });
});

describe("mounted project controls", () => {
  it("switches projects by keyboard and keeps the fleet entry available", async () => {
    await mount(<App />);
    const trigger = must(host.querySelector(".f-project-switcher__trigger"));
    await click(trigger);
    const input = must(host.querySelector(".f-project-switcher__input"));
    await act(async () => {
      input.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }),
      );
      input.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      await Promise.resolve();
    });
    expect(dom.window.location.pathname).toMatch(/^\/p\//);
    await click(must(host.querySelector(".f-project-switcher__trigger")));
    await click(
      must(
        [...host.querySelectorAll(".f-project-switcher__action")].find(
          (button) => button.textContent === "All projects",
        ),
      ),
    );
    expect(dom.window.location.pathname).toBe("/");
  });

  it("opens navigation by Ctrl+1 through Ctrl+9, search by Ctrl+K, and fleet settings", async () => {
    api.fetchSettings.mockResolvedValue({
      tenant: "default",
      provider: "claude",
      model: "claude-opus-5-5",
      providers: ["claude"],
    });
    await mount(<App />);
    const paths = [
      "/",
      "/needs",
      "/backlog",
      "/planning",
      "/pipeline",
      "/running",
      "/tokens",
      "/audit",
      "/services",
    ];
    for (let index = 1; index <= 9; index++) {
      await act(async () => {
        dom.window.dispatchEvent(
          new dom.window.KeyboardEvent("keydown", {
            key: String(index),
            ctrlKey: true,
            bubbles: true,
          }),
        );
        await Promise.resolve();
      });
      expect(dom.window.location.pathname).toBe(paths[index - 1]);
    }
    await act(async () => {
      dom.window.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "k", ctrlKey: true, bubbles: true }),
      );
      await Promise.resolve();
    });
    expect(host.querySelector('[role="dialog"]')).not.toBeNull();
    await click(must(host.querySelector('[aria-label="Fleet settings"]')));
    expect(dom.window.location.pathname).toBe("/settings");
  });

  it("toggles strip stages and clears stage and failure filters together", async () => {
    api.fetchWorkItems.mockResolvedValue([
      work("failed-plan", "acme/alpha", "failed"),
      work("queued-plan", "acme/alpha", "queued"),
    ]);
    await mount(<App />);
    await click(must(host.querySelector(".f-strip__fail")));
    expect(host.querySelector(".rt-chip--failed.active")).not.toBeNull();
    await click(must(host.querySelector(".f-strip__clear")));
    expect(host.querySelector(".rt-chip--failed.active")).toBeNull();
    const stage = must(host.querySelector(".f-strip__node"));
    await click(stage);
    expect(stage.getAttribute("aria-pressed")).toBe("true");
    await click(stage);
    expect(stage.getAttribute("aria-pressed")).toBe("false");
  });

  it("clears a failed chip when the palette selects Code", async () => {
    api.fetchWorkItems.mockResolvedValue([
      work("failed-plan", "acme/alpha", "failed"),
      work("queued-plan", "acme/alpha", "queued"),
    ]);
    await mount(<App />);
    await click(must(host.querySelector(".f-strip__fail")));
    expect(host.querySelector(".rt-chip--failed.active")).not.toBeNull();
    await click(
      must(
        [...host.querySelectorAll("button.f-side__item")].find(
          (button) => button.textContent === "Mission Control",
        ),
      ),
    );
    await act(async () => {
      dom.window.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "k", ctrlKey: true, bubbles: true }),
      );
      await Promise.resolve();
    });
    await click(
      must(
        [...host.querySelectorAll('[role="option"]')].find((row) =>
          row.textContent.includes("Filter board · Code stage"),
        ),
      ),
    );
    expect(dom.window.location.pathname).toBe("/pipeline");
    expect(host.querySelector(".rt-chip--failed.active")).toBeNull();
  });

  it("keeps a live console across views and closes it when project scope changes", async () => {
    await mount(<App />);
    await click(
      must(
        [...host.querySelectorAll("button")].find(
          (button) => button.textContent === "Live agent console",
        ),
      ),
    );
    expect(host.querySelector(".mc-term-modal")?.textContent).toContain("Alpha agent");
    await click(
      must(
        [...host.querySelectorAll("button.f-side__item")].find(
          (button) => button.textContent === "Pipeline",
        ),
      ),
    );
    expect(host.querySelector(".mc-term-modal")?.textContent).toContain("Alpha agent");
    dom.window.history.pushState({}, "", "/p/beta/running");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(host.querySelector(".mc-term-modal")).toBeNull();
  });

  it("keeps a scoped Active Tasks console across views without polling hidden tasks", async () => {
    api.fetchWorkItems.mockResolvedValue([
      work("alpha-task", "acme/alpha", "running"),
      work("beta-task", "acme/beta", "running"),
    ]);
    api.fetchLiveAgents.mockResolvedValue({
      rmux_enabled: true,
      agents: [
        {
          correlation_key: "alpha-task",
          ws_path: "/console",
          title: "Alpha agent",
          phase: null,
          streamable: true,
        },
      ],
    });
    dom.window.history.replaceState({}, "", "/p/alpha/settings");
    await mount(<App />);
    expect(api.fetchLiveAgents).not.toHaveBeenCalled();
    await click(
      must(
        [...host.querySelectorAll("button.f-side__item")].find(
          (button) => button.textContent === "Active tasks",
        ),
      ),
    );
    expect(api.fetchLiveAgents).toHaveBeenCalled();
    await click(must(host.querySelector(".rt-console-btn")));
    expect(host.querySelector(".mc-term-modal")?.textContent).toContain("Alpha agent");
    await click(
      must(
        [...host.querySelectorAll("button.f-side__item")].find(
          (button) => button.textContent === "Pipeline",
        ),
      ),
    );
    expect(host.querySelector(".mc-term-modal")?.textContent).toContain("Alpha agent");
    dom.window.history.pushState({}, "", "/p/beta/running");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(host.querySelector(".mc-term-modal")).toBeNull();
  });

  it("keeps Observe in a new tab and mounts when storage is blocked", async () => {
    vi.spyOn(dom.window.Storage.prototype, "getItem").mockImplementation(() => {
      throw new dom.window.DOMException("blocked", "SecurityError");
    });
    vi.spyOn(dom.window.Storage.prototype, "setItem").mockImplementation(() => {
      throw new dom.window.DOMException("blocked", "SecurityError");
    });
    await mount(<App />);
    expect(host.textContent).toContain("Mission Control");
    const observe = must(
      host.querySelector<HTMLAnchorElement>('a[href="https://observe.freundcloud.org.uk"]'),
    );
    expect(observe.target).toBe("_blank");
    expect(observe.rel).toContain("noopener");
    await click(must(host.querySelector('[aria-label="Collapse sidebar"]')));
    expect(host.textContent).toContain("Mission Control");
    vi.restoreAllMocks();
  });

  it("caps finished cards at eight and restores project expansion", async () => {
    api.fetchWorkItems.mockResolvedValue(
      Array.from({ length: 9 }, (_, i) => work(`done-${String(i)}`, "acme/alpha", "done")),
    );
    dom.window.history.replaceState({}, "", "/p/alpha/pipeline");
    await mount(<App />);
    await click(
      must(
        [...host.querySelectorAll("button")].find((button) =>
          button.textContent.startsWith("Finished"),
        ),
      ),
    );
    expect(host.querySelectorAll(".board-finished .f-card")).toHaveLength(8);
    await click(
      must(
        [...host.querySelectorAll("button")].find((button) => button.textContent === "Show 1 more"),
      ),
    );
    expect(host.querySelectorAll(".board-finished .f-card")).toHaveLength(9);
    await click(must(host.querySelector('[aria-label="Expand done-0"]')));
    expect(host.querySelector('[aria-label="Collapse done-0"]')).not.toBeNull();
    await click(
      must(
        [...host.querySelectorAll("button.f-side__item")].find(
          (button) => button.textContent === "Mission Control",
        ),
      ),
    );
    await click(
      must(
        [...host.querySelectorAll("button.f-side__item")].find(
          (button) => button.textContent === "Pipeline",
        ),
      ),
    );
    await click(
      must(
        [...host.querySelectorAll("button")].find((button) =>
          button.textContent.startsWith("Finished"),
        ),
      ),
    );
    expect(host.querySelector('[aria-label="Collapse done-0"]')).not.toBeNull();
  });

  it("shows the worker subtask when Pipeline progress has no percentage", async () => {
    api.fetchWorkItems.mockResolvedValue([work("alpha-task", "acme/alpha", "running")]);
    api.fetchProgress.mockResolvedValue([
      {
        correlation_key: "alpha-task",
        service: "aifactory",
        phase: "Coding",
        percent: null,
        subtask: "Writing tests",
        updated_at: "2026-01-01",
      },
    ]);
    dom.window.history.replaceState({}, "", "/p/alpha/pipeline");
    await mount(<App />);
    expect(host.querySelector(".f-card__subtitle")?.textContent).toContain("Writing tests");
  });

  it("keeps Open available on pending and rejected pipeline cards", async () => {
    api.fetchWorkItems.mockResolvedValue([
      work("pending-plan", "acme/alpha", "pending"),
      work("rejected-plan", "acme/alpha", "rejected"),
    ]);
    dom.window.history.replaceState({}, "", "/pipeline");
    await mount(<App />);
    for (const key of ["pending-plan", "rejected-plan"]) {
      if (key === "rejected-plan")
        await click(
          must(
            [...host.querySelectorAll("button")].find((button) =>
              button.textContent.startsWith("Finished"),
            ),
          ),
        );
      const card = must(
        [...host.querySelectorAll(".f-card")].find((item) => item.textContent.includes(key)),
      );
      await click(must(card.querySelector(".f-card__open")));
      expect(host.querySelector('[role="dialog"]')).not.toBeNull();
      const approve = must(host.querySelector<HTMLButtonElement>(".act--approve"));
      expect(approve.getAttribute("aria-disabled")).toBe("true");
      await click(approve);
      expect(api.proposeAction).not.toHaveBeenCalled();
      await click(must(host.querySelector('[aria-label="Close task detail"]')));
    }
  });

  it("restores breadcrumb focus after selection and Escape from footer", async () => {
    const picked = vi.fn();
    const viewAll = vi.fn();
    await mount(
      <ProjectBreadcrumb
        projects={[{ slug: "alpha", name: "Alpha" }]}
        currentSlug="missing"
        onSelect={picked}
        onViewAll={viewAll}
      />,
    );
    expect(host.textContent).toContain("Choose a project");
    const trigger = must(host.querySelector(".proj-bc-btn"));
    await click(trigger);
    await act(async () => {
      must(host.querySelector("input")).dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }),
      );
      await Promise.resolve();
    });
    expect(picked).toHaveBeenCalledWith("alpha");
    expect(dom.window.document.activeElement).toBe(trigger);
    await click(trigger);
    const footer = must(host.querySelector(".proj-bc-all"));
    await act(async () => {
      footer.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
      await Promise.resolve();
    });
    expect(dom.window.document.activeElement).toBe(trigger);
    expect(host.querySelector(".proj-bc-menu")).toBeNull();
    await click(trigger);
    await click(must(host.querySelector(".proj-bc-all")));
    expect(viewAll).toHaveBeenCalledOnce();
    expect(dom.window.document.activeElement).toBe(trigger);
  });

  it("only links resolved linked projects in the switcher", async () => {
    await mount(<PortalSwitcher project={undefined} />);
    expect(host.querySelector('a[href*="/p/"]')).toBeNull();
  });

  it.each([
    { path: "/p/beta/backlog", selectedProject: "beta", choose: false, expected: 2 },
    { path: "/backlog", selectedProject: "alpha", choose: false, expected: undefined },
    { path: "/backlog", selectedProject: "alpha", choose: true, expected: 2 },
  ])("creates a card from $path with repository $expected", async ({ path, selectedProject, choose, expected }) => {
    dom.window.history.replaceState({}, "", path);
    await mount(<App />);
    await click(
      must(
        [...host.querySelectorAll("button")].find((button) =>
          button.textContent.includes("New card"),
        ),
      ),
    );
    const project = must(host.querySelector<HTMLSelectElement>(".card-form select"));
    expect(project.value).toBe(selectedProject);
    expect(host.querySelectorAll<HTMLSelectElement>(".card-form select")[1]?.value)
      .toBe(selectedProject === "beta" ? "2" : "1");
    if (choose) {
      await act(async () => {
        project.value = "beta";
        project.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
        await Promise.resolve();
      });
    }
    const title = must(host.querySelector<HTMLInputElement>('input[placeholder="Title"]'));
    await act(async () => {
      title.focus();
      const setter = must(
        Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")?.set?.bind(
          title,
        ),
      );
      setter("New card title");
      title.dispatchEvent(new dom.window.KeyboardEvent("keyup", { key: "d", bubbles: true }));
      title.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
      await Promise.resolve();
    });
    await click(
      must(
        [...host.querySelectorAll("button")].find((button) => button.textContent.includes("Save")),
      ),
    );
    expect(api.createCard).toHaveBeenCalledWith(expect.objectContaining({ title: "New card title" }));
    const payload: unknown = api.createCard.mock.calls[0]?.[0];
    if (expected === undefined) {
      expect(payload).not.toHaveProperty("repository_id");
    } else {
      expect(payload).toHaveProperty("repository_id", expected);
    }
  });

  it("lists a remote-less registry project in navigation using the server slug", async () => {
    api.fetchProjects.mockResolvedValue([unconnected]);
    api.resolveProject.mockResolvedValue({ project: unconnected });
    await mount(<App />);
    await click(must(host.querySelector(".f-project-switcher__trigger")));
    const projectButton = must([...host.querySelectorAll('[role="option"]')].find(
      (option) => option.textContent === "Registry Only",
    ));
    await click(projectButton);
    expect(dom.window.location.pathname).toBe("/p/registry-only");
  });

  it("keeps a scoped card draft on an unconnected project and shows both reasons", async () => {
    api.fetchProjects.mockResolvedValue([...projects, unconnected]);
    api.resolveProject.mockResolvedValue({ project: unconnected });
    dom.window.history.replaceState({}, "", "/p/registry-only/backlog");
    await mount(<App />);
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent.includes("New card"))));
    expect(host.querySelector<HTMLSelectElement>(".card-form select")?.value).toBe("registry-id");
    expect(host.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled).toBe(true);
    expect(host.textContent).toContain("mount/acme/widgets: This connection uses an unsupported mount prefix.");
    expect(host.textContent).toContain("acme/missing: Connect a Git host for this repository.");
  });

  it("defaults a scoped card draft to the primary repository and hides archived project choices", async () => {
    const alpha = {
      ...must(projects[0]),
      repository_ids: [1, 3],
      repo_paths: ["acme/alpha", "acme/primary"],
      repositories: [
        { repository_id: 1, path: "acme/alpha", provider: "github", primary: false },
        { repository_id: 3, path: "acme/primary", provider: "github", primary: true },
      ],
    };
    const beta = { ...must(projects[1]), archived: true };
    api.fetchProjects.mockResolvedValue([alpha, beta]);
    api.resolveProject.mockResolvedValue({ project: alpha });
    dom.window.history.replaceState({}, "", "/p/alpha/backlog");
    await mount(<App />);
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent.includes("New card"))));
    const [projectPicker, repoPicker] = host.querySelectorAll<HTMLSelectElement>(".card-form select");
    expect(projectPicker?.value).toBe("alpha");
    expect([...must(projectPicker).options].map((option) => option.value)).toEqual(["", "alpha"]);
    expect(repoPicker?.value).toBe("3");
  });

  it("preselects the default repository and sends a changed repository on edit", async () => {
    await mount(
      <BacklogView
        reloadSignal={0}
        projects={catalogProjects(projects, connections)}
        defaultRepositoryId={1}
      />,
    );
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent.includes("New card"))));
    expect(host.querySelector<HTMLSelectElement>(".card-form select")?.value).toBe("alpha");
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Cancel")));
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Edit")));
    const select = must(host.querySelector<HTMLSelectElement>(".card-form select"));
    await act(async () => {
      select.value = "beta";
      select.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
      await Promise.resolve();
    });
    await click(must(host.querySelector('button[type="submit"]')));
    expect(api.patchCard).toHaveBeenCalledWith("alpha-task", expect.objectContaining({ repository_id: 2 }));
  });

  it.each([
    [1, "Not this issue’s repository"],
    [null, "No registered repository for this issue"],
  ])("says when a card's issue is not in its repository (bound to %s)", async (bound, warning) => {
    api.fetchCards.mockResolvedValue([
      { ...card("alpha-task", 1), repository_id: bound, issue_ref: "acme/website#7" },
    ]);
    await mount(
      <BacklogView
        reloadSignal={0}
        projects={catalogProjects(projects, connections)}
        defaultRepositoryId={1}
      />,
    );
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Edit")));
    expect(host.querySelector(".card-form")?.textContent).toContain(`${warning}: plan, code and test are refused.`);
  });

  it("shows a tracked target as text and omits the target from PATCH", async () => {
    api.fetchCards.mockResolvedValue([{ ...card("alpha-task", 1), issue_ref: "acme/alpha#7" }]);
    await mount(
      <BacklogView
        reloadSignal={0}
        projects={catalogProjects(projects, connections)}
        defaultRepositoryId={1}
      />,
    );
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Edit")));
    expect(host.querySelector(".card-form")?.textContent).toContain("Repository: acme/alpha");
    expect(host.querySelector(".card-form")?.textContent).toContain("Issue: acme/alpha#7");
    expect(host.querySelectorAll(".card-form select")).toHaveLength(2); // Status and Tier
    await choose('[aria-label="Tier"]', "low"); // an unchanged form sends no PATCH
    await click(must(host.querySelector('button[type="submit"]')));
    const patch: unknown = api.patchCard.mock.calls[0]?.[1];
    expect(patch).toBeDefined();
    expect(patch).not.toHaveProperty("repository_id");
  });

  it("saves only what the person changed when the card moved while the form was open", async () => {
    const view = (reloadSignal: number) => (
      <BacklogView
        reloadSignal={reloadSignal}
        projects={catalogProjects(projects, connections)}
        defaultRepositoryId={1}
      />
    );
    // Criteria the form normalises: untouched, they must not be resent.
    const criteria = { acceptance_criteria: ["  first  ", "", "second"] };
    api.fetchCards.mockResolvedValue([{ ...card("alpha-task", 1), ...criteria }]);
    await mount(view(0));
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Edit")));
    api.fetchCards.mockResolvedValue([{ ...card("alpha-task", 2), ...criteria, status: "done" }]);
    await mount(view(1));
    await choose('[aria-label="Tier"]', "low");
    await click(must(host.querySelector('button[type="submit"]')));
    expect(api.patchCard.mock.calls).toEqual([["alpha-task", { tier: "low" }]]);
  });

  it("does not send the repository when the card gained an issue while the form was open", async () => {
    const view = (reloadSignal: number) => (
      <BacklogView
        reloadSignal={reloadSignal}
        projects={catalogProjects(projects, connections)}
        defaultRepositoryId={1}
      />
    );
    api.fetchCards.mockResolvedValue([card("alpha-task", 1)]);
    await mount(view(0));
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Edit")));
    await choose(".card-form select", "beta");
    api.fetchCards.mockResolvedValue([{ ...card("alpha-task", 1), issue_ref: "acme/alpha#7" }]);
    await mount(view(1));
    await choose('[aria-label="Tier"]', "low");
    await click(must(host.querySelector('button[type="submit"]')));
    expect(api.patchCard.mock.calls).toEqual([["alpha-task", { tier: "low" }]]);
  });

  it("sends nothing when the edit form is saved unchanged", async () => {
    await mount(<BacklogView reloadSignal={0} />);
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Edit")));
    await click(must(host.querySelector('button[type="submit"]')));
    expect(api.patchCard).not.toHaveBeenCalled();
    expect(host.querySelector(".card-form")).toBeNull();
  });

  it.each([
    ["Backlog", BacklogView],
    ["Kanban", PlanningBoard],
  ] as const)("%s refreshes pending issue states after a move and confirms only on click", async (_name, View) => {
    const tracked = { ...card("alpha-task", 1), issue_ref: "acme/alpha#7" };
    const done = { ...tracked, status: "done" };
    api.fetchCards.mockResolvedValue([tracked]);
    api.patchCard.mockImplementation(() => {
      api.fetchCards.mockResolvedValue([done]);
      api.fetchPendingIssueStates.mockResolvedValue([
        { card_key: tracked.card_key, wanted: "closed", issue_ref: tracked.issue_ref },
      ]);
      return Promise.resolve(done);
    });
    api.confirmIssueState.mockImplementation(() => {
      api.fetchPendingIssueStates.mockResolvedValue([]);
      return Promise.resolve({ ok: true, error: null });
    });

    await mount(<View reloadSignal={0} />);
    expect(api.fetchPendingIssueStates).toHaveBeenCalledExactlyOnceWith("default");
    const status = must(host.querySelector<HTMLSelectElement>('[aria-label="Status of alpha-task"]'));
    await act(async () => {
      status.value = "done";
      status.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
      await Promise.resolve();
    });
    expect(api.patchCard).toHaveBeenCalledWith("alpha-task", { status: "done" });
    expect(api.confirmIssueState).not.toHaveBeenCalled();
    await click(must([...host.querySelectorAll("button")].find(
      (button) => button.textContent === "Close issue on GitHub?",
    )));
    expect(api.confirmIssueState).toHaveBeenCalledExactlyOnceWith("alpha-task", "closed");
    expect(api.fetchPendingIssueStates).toHaveBeenCalledTimes(3);
    expect(host.textContent).not.toContain("Close issue on GitHub?");
  });

  it("shows connection reasons as text, selects registry projects, and patches the import flag", async () => {
    api.fetchProjects.mockResolvedValue([unconnected]);
    await mount(<GitConnectionsPanel tenant="default" reloadSignal={0} />);
    expect(host.textContent).toContain("mount/acme/widgets: This connection uses an unsupported mount prefix.");
    expect(host.textContent).toContain("acme/missing: Connect a Git host for this repository.");
    const toggle = must(host.querySelector<HTMLInputElement>('[aria-label="Automatic issue import for acme/alpha"]'));
    expect(toggle.checked).toBe(true);
    await click(toggle);
    expect(api.updateGitRepository).toHaveBeenCalledWith("default", 1, { import_enabled: false });
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Add repository")));
    const registry = must(host.querySelector<HTMLSelectElement>("select#add-1-aifactory"));
    expect([...registry.options].map((option) => option.textContent)).toContain("Registry Only");
  });

  it("hands the connections to the app's planning and pipeline views (#743)", async () => {
    api.fetchCards.mockResolvedValue([
      card("alpha-task", 1),
      CardSchema.parse({
        ...card("stray", 1),
        issue_ref: "acme/website#1",
        repository_id: null,
        project_id: "alpha",
      }),
    ]);
    api.fetchWorkItems.mockResolvedValue([
      work("alpha-task", "acme/alpha", "running"),
      work("stray", "acme/website", "running"),
    ]);
    dom.window.history.replaceState({}, "", "/p/alpha/planning");
    await mount(<App />);
    expect(host.textContent).toContain("alpha-task");
    expect(host.textContent).not.toContain("stray");
    dom.window.history.pushState({}, "", "/p/alpha/pipeline");
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.PopStateEvent("popstate"));
      await Promise.resolve();
    });
    expect(host.textContent).toContain("alpha-task");
    expect(host.textContent).not.toContain("stray");
  });

  it("keeps a card with an unregistered issue off the project board (#743)", async () => {
    api.fetchCards.mockResolvedValue([
      card("alpha-task", 1),
      CardSchema.parse({
        ...card("stray", 1),
        issue_ref: "acme/website#1",
        repository_id: null,
        project_id: "alpha",
      }),
    ]);
    const alpha = catalogProjects(projects, connections)[0];
    await mount(<PlanningBoard reloadSignal={0} project={alpha} connections={connections} />);
    expect(host.textContent).toContain("alpha-task");
    expect(host.textContent).not.toContain("stray");
    await mount(<BacklogView reloadSignal={0} project={alpha} />);
    expect(host.textContent).toContain("alpha-task"); // hand-made, no issue: stays
    expect(host.textContent).not.toContain("stray");
    await mount(<PlanningBoard reloadSignal={0} connections={connections} />);
    expect(host.textContent).toContain("stray");
    expect(host.textContent).toContain("No registered repository");
    await mount(<BacklogView reloadSignal={0} />);
    expect(host.textContent).toContain("stray");
    // One mark: the stray card's, none on the hand-made card.
    expect(host.textContent.split("No registered repository")).toHaveLength(2);
  });

  it("gives a user with limited access no 'No registered repository' mark (#743)", async () => {
    const limited = { ...connections, restricted: true };
    api.fetchGitConnections.mockResolvedValue(limited);
    api.fetchCards.mockResolvedValue([
      CardSchema.parse({
        ...card("hidden", 1),
        issue_ref: "acme/secret#1",
        repository_id: null,
        project_id: "alpha",
      }),
    ]);
    const alpha = catalogProjects(projects, connections)[0];
    await mount(<PlanningBoard reloadSignal={0} project={alpha} connections={limited} />);
    expect(host.textContent).toContain("hidden");
    expect(host.textContent).not.toContain("No registered repository");
    await mount(<BacklogView reloadSignal={0} project={alpha} />);
    expect(host.textContent).toContain("hidden");
    expect(host.textContent).not.toContain("No registered repository");
    // Nor in the edit form, for an unpinned card or one pinned to a hidden repository.
    for (const repository_id of [null, 999]) {
      api.fetchCards.mockResolvedValue([
        CardSchema.parse({
          ...card("hidden", 1),
          issue_ref: "acme/secret#1",
          repository_id,
          project_id: "alpha",
        }),
      ]);
      await mount(<BacklogView reloadSignal={repository_id ?? 0} project={alpha} />);
      await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Edit")));
      expect(host.textContent).toContain("Issue: acme/secret#1");
      expect(host.textContent).not.toContain("plan, code and test are refused");
      await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Cancel")));
    }
  });

  it("shows only the selected project's sync health", async () => {
    await mount(
      <PlanningBoard
        reloadSignal={0}
        project={{
          id: "alpha",
          name: "Alpha",
          createdAt: "",
          repositoryIds: [1],
          repoPaths: ["acme/alpha"],
        }}
        defaultRepositoryId={1}
      />,
    );
    expect(host.querySelector(".card-sync__age")?.textContent).toContain("STALE");
  });

  it("filters federated task hits to scoped item keys", async () => {
    api.searchWorkItems.mockResolvedValue([
      {
        correlation_key: "beta-task",
        title: "Beta secret",
        services: [],
        repo: "acme/beta",
        status: null,
        score: 1,
        matched_on: [],
        updated_at: null,
      },
    ]);
    function Palette() {
      const [open, setOpen] = useState(true);
      return (
        <CommandPalette
          open={open}
          onClose={() => {
            setOpen(false);
          }}
          commands={[]}
          onOpenTask={vi.fn()}
          taskKeys={new Set(["alpha-task"])}
          initialQuery="Beta"
        />
      );
    }
    await mount(<Palette />);
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 180));
    });
    expect(host.textContent).not.toContain("Beta secret");
  });

  it("switches to Pipeline with Failed chip selected when clicking the strip failure badge, showing finished/other-stage failures (#576 B15)", async () => {
    api.fetchWorkItems.mockResolvedValueOnce([
      // A task whose plan stage failed and has no active stage (would otherwise be in Finished)
      WorkItemSchema.parse({
        correlation_key: "plan-fail-finished",
        title: "Plan failed task",
        timeline: [],
        pfactory: { task_id: "pf-1", status: "failed", phase: "plan", repo: "acme/alpha" },
        aifactory: { task_id: null, status: null, phase: null },
        tfactory: { task_id: null, status: null, phase: null },
      }),
      // A task whose code stage failed while test stage is still running (in another active column)
      WorkItemSchema.parse({
        correlation_key: "code-fail-active-test",
        title: "Code failed but test active",
        timeline: [],
        pfactory: { task_id: "pf-2", status: "done", phase: "plan", repo: "acme/alpha" },
        aifactory: { task_id: "ai-2", status: "failed", phase: "code", repo: "acme/alpha" },
        tfactory: { task_id: "tf-2", status: "running", phase: "test", repo: "acme/alpha" },
      }),
      work("running-no-failure", "acme/alpha", "running"),
      work("queued-no-failure", "acme/alpha", "queued"),
    ]);
    dom.window.history.replaceState({}, "", "/");
    await mount(<App />);
    const failBadges = [...host.querySelectorAll("button.f-strip__fail")];
    expect(failBadges.length).toBeGreaterThanOrEqual(2);
    // Click the Plan stage failure badge
    await click(must(failBadges[0]));
    expect(dom.window.location.pathname).toBe("/pipeline");
    expect(host.querySelector(".rt-chip--failed.active")).not.toBeNull();
    expect(host.textContent).toContain("Plan failed task");

    // Click the Code stage failure badge — shows the task even though its activeStage is tfactory
    const codeFailBadge = must(
      [...host.querySelectorAll("button.f-strip__fail")].find((b) =>
        (b.getAttribute("aria-label") ?? "").includes("Code"),
      ),
    );
    await click(codeFailBadge);
    expect(host.textContent).toContain("Code failed but test active");
    await click(
      must([...host.querySelectorAll("button")].find((b) => b.textContent.includes("Finished"))),
    );
    expect(host.querySelector(".board-finished")?.textContent).not.toContain(
      "Code failed but test active",
    );
    expect(host.querySelector(".board-finished")?.textContent).not.toContain("Plan failed task");
    expect(host.querySelector(".board-finished")?.textContent).not.toContain("running-no-failure");
    expect(host.querySelector(".board-finished")?.textContent).not.toContain("queued-no-failure");
    await click(
      must([...host.querySelectorAll("button")].find((b) => b.textContent.startsWith("All "))),
    );
    expect(host.querySelector(".rt-chip--failed.active")).toBeNull();
    await click(must(host.querySelector(".f-side__item:not([aria-current])")));
    await click(
      must(
        [...host.querySelectorAll("button.f-side__item")].find((b) => b.textContent === "Pipeline"),
      ),
    );
    expect(host.querySelector(".rt-chip--failed.active")).toBeNull();
  });

  it("reopens a compact done card on PlanningBoard and persists local Dismiss / Show hidden in NeedsYouView (#576 B14, B16)", async () => {
    const doneCard = CardSchema.parse({
      ...card("alpha-task", 1),
      status: "done",
      updated_at: "2026-07-26T10:00:00Z",
    });
    api.fetchCards.mockResolvedValue([doneCard]);
    await mount(<PlanningBoard reloadSignal={0} />);
    const doneCol = must(host.querySelector(".column--card-done"));
    expect(doneCol.querySelector(".card-pl--compact")).not.toBeNull();
    expect(doneCol.textContent).not.toContain("▲");
    const status = must(doneCol.querySelector<HTMLSelectElement>("select.card-select--move"));
    await act(async () => {
      status.value = "ready";
      status.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
      await Promise.resolve();
    });
    expect(api.patchCard).toHaveBeenCalledWith("alpha-task", { status: "ready" });
    expect(
      host.querySelector(".column--card-ready .card-pl:not(.card-pl--compact)"),
    ).not.toBeNull();

    // Dismiss in NeedsYouView hides the item into localStorage and offers Show hidden
    const reviewItem = WorkItemSchema.parse({
      correlation_key: "needs-1",
      title: "Review me",
      timeline: [],
      updated_at: new Date().toISOString(),
      pfactory: { task_id: "sess-1", status: "human_review", phase: "plan", repo: "acme/alpha" },
      aifactory: { task_id: null, status: null, phase: null },
      tfactory: { task_id: null, status: null, phase: null },
    });
    api.fetchWorkItems.mockResolvedValue([reviewItem]);
    dom.window.history.replaceState({}, "", "/needs");
    await mount(<App />);
    expect(host.textContent).toContain("Review me");
    const dismissBtn = must(
      [...host.querySelectorAll("button.ny-dismiss")].find((b) => b.textContent === "Dismiss"),
    );
    await click(dismissBtn);
    expect(host.querySelector(".ny")?.textContent).not.toContain("Review me");
    await mount(<div />);
    await mount(<App />);
    expect(host.querySelector(".ny")?.textContent).not.toContain("Review me");
    const showHiddenBtn = must(
      [...host.querySelectorAll("button.ny-chip")].find((b) =>
        b.textContent.includes("Show hidden"),
      ),
    );
    await click(showHiddenBtn);
    expect(host.textContent).toContain("Review me");
    await click(must(host.querySelector("button.ny-open")));
    expect(host.querySelector('[role="dialog"]')).not.toBeNull();
    const codeReview = WorkItemSchema.parse({
      ...reviewItem,
      pfactory: { ...reviewItem.pfactory, status: "done" },
      aifactory: { ...reviewItem.aifactory, status: "human_review" },
    });
    api.fetchWorkItems.mockResolvedValue([codeReview]);
    await mount(<div />);
    await mount(<App />);
    expect(host.textContent).toContain("Review me");
  });
});

// #714: a stage that finishes reaches the board without Refresh.
describe("cards follow the live feed", () => {
  const settle = () =>
    act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 1100));
    });
  const send = async (message: unknown) => {
    await act(async () => {
      must(feed)(message);
      await Promise.resolve();
    });
  };
  const event = { type: "workitem", item: work("alpha-task", "acme/alpha", "success") };
  const finished = (key: string) => ({ ...card(key, 1), title: `${key} finished` });
  const open = async (view: string) => {
    dom.window.history.replaceState({}, "", `/p/alpha/${view}`);
    await mount(<App />);
    api.fetchCards.mockClear();
    api.fetchCards.mockResolvedValue([finished("alpha-task")]);
  };

  it("refetches once for a burst of workitem messages, with no loading text", async () => {
    await open("planning");
    const pendingReads = api.fetchPendingIssueStates.mock.calls.length;
    for (let i = 0; i < 5; i++) await send(event);
    expect(host.textContent).not.toContain("Loading");
    await settle();
    expect(api.fetchCards).toHaveBeenCalledTimes(1);
    expect(api.fetchPendingIssueStates.mock.calls.length).toBe(pendingReads + 1);
    expect(host.textContent).toContain("alpha-task finished");
  });

  it("re-reads under a steady stream of messages, not only once it stops", async () => {
    await open("planning");
    for (let i = 0; i < 5; i++) {
      await send(event);
      await act(() => new Promise<void>((resolve) => setTimeout(resolve, 300)));
    }
    expect(api.fetchCards).toHaveBeenCalled();
  });

  // The progress poll settles a card 10 minutes after the work item changed, and
  // sends no message then.
  it("re-reads on a slow interval with no message at all", async () => {
    const interval = vi.spyOn(dom.window, "setInterval");
    await open("planning");
    const [run] = must(interval.mock.calls.find((call) => call[1] === 30_000));
    act(() => {
      (run as () => void)();
    });
    await settle();
    expect(host.textContent).toContain("alpha-task finished");
  });

  it("shows no loading text while the feed's read is in flight", async () => {
    await open("backlog");
    api.fetchCards.mockReturnValue(new Promise(() => undefined));
    await send(event);
    await settle();
    expect(api.fetchCards).toHaveBeenCalledTimes(1);
    expect(host.textContent).not.toContain("Loading");
  });

  it("keeps the cards and says nothing when the feed's read fails", async () => {
    await open("planning");
    api.fetchCards.mockRejectedValue(new Error("feed read broke"));
    await send(event);
    await settle();
    expect(api.fetchCards).toHaveBeenCalledTimes(1);
    expect(host.textContent).toContain("alpha-task");
    expect(host.textContent).not.toContain("feed read broke");
  });

  it("does not cancel a slow read the user asked for, and reads again after it", async () => {
    let fail: (e: Error) => void = () => undefined;
    let held = false;
    await open("planning");
    // The board's read passes its filters; useDashboard's own read passes none.
    api.fetchCards.mockImplementation((filters?: unknown) => {
      if (!filters || held) return Promise.resolve([finished("alpha-task")]);
      held = true;
      return new Promise((_, reject) => (fail = reject));
    });
    const reads = () => api.fetchCards.mock.calls.filter((call) => call.length).length;
    await click(must(host.querySelector('button[aria-label="Refresh"]')));
    await send(event);
    await settle();
    expect(reads()).toBe(1);
    await act(async () => {
      fail(new Error("list failed"));
      await Promise.resolve();
    });
    expect(reads()).toBe(2);
    expect(host.textContent).toContain("list failed");
  });

  const moveFirst = async () => {
    const move = must(host.querySelector<HTMLSelectElement>(".column select"));
    await act(async () => {
      move.value = "in_progress";
      move.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
      await Promise.resolve();
    });
  };

  it("drops a feed read sent before a move and answered after it", async () => {
    let answer: (list: Card[]) => void = () => undefined;
    await open("planning");
    api.fetchCards.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
    await send(event);
    await settle();
    const moved = { ...card("alpha-task", 1), status: "in_progress", title: "moved" } as Card;
    api.patchCard.mockResolvedValue(moved);
    api.fetchCards.mockResolvedValue([moved]);
    await moveFirst();
    await act(async () => {
      answer([{ ...card("alpha-task", 1), title: "stale" }]);
      await Promise.resolve();
    });
    expect(host.textContent).not.toContain("stale");
    expect(host.textContent).toContain("moved");
    expect(api.fetchCards).toHaveBeenCalledTimes(2);
  });

  it("drops a feed read that was in flight when a form opened", async () => {
    let answer: (list: Card[]) => void = () => undefined;
    await open("backlog");
    api.fetchCards.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
    await send(event);
    await settle();
    expect(api.fetchCards).toHaveBeenCalledTimes(1); // in flight now
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Edit")));
    await act(async () => {
      answer([]);
      await Promise.resolve();
    });
    expect(host.querySelector(".card-form")).not.toBeNull();
  });

  it("holds the update while a card is being edited", async () => {
    await open("backlog");
    await click(must([...host.querySelectorAll("button")].find((b) => b.textContent === "Edit")));
    const form = must(host.querySelector(".card-form"));
    await send(event);
    await settle();
    expect(api.fetchCards).not.toHaveBeenCalled();
    expect(host.querySelector(".card-form")).toBe(form);
    await click(must([...form.querySelectorAll("button")].find((b) => b.textContent === "Cancel")));
    expect(host.textContent).toContain("alpha-task finished");
  });

  it("keeps a feed update that lands while a stage is being started", async () => {
    const tiered = { ...card("alpha-task", 1), tier: "low" as const };
    api.fetchCards.mockResolvedValue([tiered, card("alpha-two", 1)]);
    let started: (value: unknown) => void = () => undefined;
    api.runCardStage.mockReturnValue(new Promise((resolve) => (started = resolve)));
    await open("planning");
    api.fetchCards.mockResolvedValue([tiered, finished("alpha-two")]);
    await act(async () => {
      must(host.querySelector<HTMLElement>('[aria-label="Plan alpha-task"]')).click();
      await Promise.resolve();
    });
    expect(api.runCardStage).toHaveBeenCalledTimes(1);
    await send(event);
    await settle();
    expect(host.textContent).not.toContain("alpha-two finished"); // it waits
    await act(async () => {
      started({ stage: { dispatched: true }, card: tiered });
      await Promise.resolve();
    });
    expect(host.textContent).toContain("alpha-two finished");
  });

  it("keeps a feed update that lands while a move is being saved", async () => {
    api.fetchCards.mockResolvedValue([card("alpha-task", 1), card("alpha-two", 1)]);
    let saved: (value: Card) => void = () => undefined;
    api.patchCard.mockReturnValue(new Promise<Card>((resolve) => (saved = resolve)));
    await open("planning");
    api.fetchCards.mockResolvedValue([card("alpha-task", 1), finished("alpha-two")]);
    const move = must(host.querySelector<HTMLSelectElement>(".column select"));
    await act(async () => {
      move.value = "in_progress";
      move.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
      await Promise.resolve();
    });
    expect(api.patchCard).toHaveBeenCalledWith("alpha-task", { status: "in_progress" });
    await send(event);
    await settle();
    await act(async () => {
      saved({ ...card("alpha-task", 1), status: "in_progress" });
      await Promise.resolve();
    });
    expect(host.textContent).toContain("alpha-two finished");
  });
});
