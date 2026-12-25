import type {
  Card,
  GitConnections,
  ProjectRepositoryIssue,
  TenantProject,
  WorkItem,
} from "./api";
import { issueCardRepository, issueRepositoryUnregistered } from "./cards";
import { NAV, type View } from "./dashboard";

export type CockpitProject = {
  id: string;
  name: string;
  slug?: string;
  createdAt: string;
  repositoryIds: number[];
  repoPaths: string[];
  archived?: boolean;
  repositories?: { id: number; path: string; primary?: boolean }[];
  repositoryIssues?: ProjectRepositoryIssue[];
};

export function catalogProjects(
  catalog: TenantProject[],
  connections: GitConnections | null,
): CockpitProject[] {
  const repoPaths = new Map(
    (connections?.connections ?? []).flatMap((connection) =>
      connection.repositories.map((repo) => [repo.id, repo.project] as const),
    ),
  );
  return catalog.map((project) => ({
    id: project.id,
    slug: project.slug,
    name: project.name,
    createdAt: project.created_at,
    repositoryIds: project.repository_ids,
    repoPaths: project.repo_paths,
    archived: project.archived ?? false,
    repositories: project.repositories
      ? project.repositories.map((repo) => ({
          id: repo.repository_id,
          path: repo.path,
          primary: repo.primary,
        }))
      : project.repository_ids.map((id) => ({
          id,
          path: repoPaths.get(id) ?? `Repository #${String(id)}`,
        })),
    repositoryIssues: project.repository_issues ?? [],
  }));
}

const REPOSITORY_REASONS: Record<string, string> = {
  unsupported_mount_prefix: "This connection uses an unsupported mount prefix.",
  connect_required: "Connect a Git host for this repository.",
  ambiguous: "More than one Git connection matches this repository.",
  conflict: "This repository conflicts with another project.",
  unresolved: "The registry could not resolve this repository.",
  invalid_repository_path: "This repository path is invalid.",
  not_linked: "This repository is waiting to be linked.",
};

export const repositoryReason = (reason: string): string =>
  REPOSITORY_REASONS[reason] ?? reason.replaceAll("_", " ");

export function projectRepositories(project: CockpitProject | undefined) {
  return project?.repositories ?? project?.repositoryIds.map((id) => ({
    id,
    path: (project.repositoryIds.length === 1 ? project.repoPaths[0] : undefined) ?? `Repository #${String(id)}`,
    primary: false,
  })) ?? [];
}

export type CockpitRoute =
  | { kind: "all"; view: View; canonical: string }
  | { kind: "project"; ref: string; view: View; canonicalViewSeg: string }
  | { kind: "redirect"; to: string };

const viewFor = (segment: string): View | undefined =>
  segment === "preferences" ? "preferences" : NAV.find((entry) => entry.id === segment)?.id;

export function parseCockpitRoute(pathname: string): CockpitRoute {
  if (pathname === "/projects" || pathname === "/projects/") return { kind: "redirect", to: "/" };
  const parts = pathname.split("/");
  if (parts[1] === "p" && parts[2]) {
    let ref = parts[2];
    try {
      ref = decodeURIComponent(ref);
    } catch {
      /* preserve the raw reference */
    }
    const base = `/p/${encodeURIComponent(ref)}`;
    const segment = parts[3];
    if (segment && ["tokens", "audit", "services", "preferences"].includes(segment)) {
      return { kind: "redirect", to: `/${segment}` };
    }
    if (parts.length > 4 || (segment && !viewFor(segment))) return { kind: "redirect", to: base };
    const view = segment && segment !== "overview" ? viewFor(segment) : "overview";
    if (!view || segment === "overview" || pathname !== buildCockpitPath(ref, view)) {
      return { kind: "redirect", to: buildCockpitPath(ref, view ?? "overview") };
    }
    return { kind: "project", ref, view, canonicalViewSeg: view === "overview" ? "" : `/${view}` };
  }
  if (pathname === "/") return { kind: "all", view: "overview", canonical: "/" };
  const view = parts.length === 2 ? viewFor(parts[1] ?? "") : undefined;
  if (view && view !== "overview") return { kind: "all", view, canonical: `/${view}` };
  return { kind: "redirect", to: "/" };
}

export function buildCockpitPath(slug: string | null, view: View): string {
  const base = slug === null ? "" : `/p/${encodeURIComponent(slug)}`;
  return `${base}${view === "overview" ? "" : `/${view}`}` || "/";
}

/**
 * The project id or repository id a card belongs to; undefined when it belongs to
 * none (#743). An unpinned card with an issue follows the issue's repository. When
 * no repository holds the issue, a stored project id that is only the default's
 * the current default's does not count. Any other one is kept: it may belong to a
 * repository this user cannot see (or be a former default's stamp). A user with
 * limited access never gets "none".
 */
function cardOwner(
  card: Card,
  defaultRepoId: number | null | undefined,
  connections: GitConnections | null | undefined,
): number | string | null | undefined {
  const repository =
    card.repository_id == null ? issueCardRepository(connections, card) : undefined;
  if (repository) {
    // The key the server groups projects by; repository_ids can omit an unlinked repository.
    if (!issueRepositoryUnregistered(connections, card)) {
      return repository.aifactory_project_id ?? repository.id;
    }
    // With a partial list the issue's repository may just be hidden: never say it is missing.
    if (
      !connections?.restricted &&
      (card.project_id == null || card.project_id === repository.aifactory_project_id)
    ) {
      return undefined;
    }
  }
  return card.project_id ?? card.repository_id ?? defaultRepoId ?? null;
}

/** True when the card is on no project's board, only under All projects. */
export const isStrayCard = (card: Card, connections: GitConnections | null | undefined): boolean =>
  cardOwner(card, null, connections) === undefined;

const ownedBy = (owner: number | string | null | undefined, project: CockpitProject): boolean =>
  typeof owner === "string" ? owner === project.id : project.repositoryIds.includes(owner ?? -1);

export function filterCardsForProject(
  cards: Card[],
  project: CockpitProject | null,
  defaultRepoId: number | null | undefined,
  connections?: GitConnections | null,
): Card[] {
  if (!project) return cards;
  return cards.filter((card) => ownedBy(cardOwner(card, defaultRepoId, connections), project));
}

export function filterWorkItemsForProject(
  items: WorkItem[],
  project: CockpitProject | null,
  cards: Card[],
  projects: CockpitProject[],
  defaultRepoId: number | null | undefined,
  connections?: GitConnections | null,
): WorkItem[] {
  if (!project) return items;
  const byKey = new Map<string, number | string | null>();
  for (const card of cards) {
    if (!card.correlation_key) continue;
    const owner = cardOwner(card, defaultRepoId, connections);
    if (owner === undefined) continue; // belongs to none: the item's own repo decides
    byKey.set(
      card.correlation_key,
      byKey.has(card.correlation_key) && byKey.get(card.correlation_key) !== owner ? null : owner,
    );
  }
  return items.filter((item) => {
    if (byKey.has(item.correlation_key)) return ownedBy(byKey.get(item.correlation_key), project);
    const paths = [item.pfactory.repo, item.aifactory.repo, item.tfactory.repo].filter(Boolean);
    const owners = projects.filter((candidate) =>
      paths.some((repo) =>
        candidate.repoPaths.some((path) => path.toLowerCase() === repo?.toLowerCase()),
      ),
    );
    return owners.length === 1 && owners[0]?.id === project.id;
  });
}
