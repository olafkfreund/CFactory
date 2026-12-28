// Backlog — the planning card list (RFC-0019 Phase 1, #302). One priority-ordered
// list of every card, filterable, with inline create and inline edit. The Kanban
// arrangement of the same cards lives in PlanningBoard.tsx; everything the two
// share is in cards.ts (data hook + optimistic mutation) and CardParts.tsx (chrome).
import { useEffect, useMemo, useState } from "react";
import {
  createCard,
  deleteCard,
  fetchGitConnections,
  fetchProjects,
  fetchSettings,
  type Card,
  type CardFilters,
  type CardPatch,
  type CardStatus,
  type CardTier,
  type GitConnections,
  type TenantProject,
} from "./api";
import {
  byPriority,
  CARD_STATUSES,
  CARD_TIERS,
  matchesQuery,
  useCards,
  issueCardRepository,
  issueRepositoryUnregistered,
  issueUrlResolver,
} from "./cards";
import { CardBanners, CardBody, CardFilterBar } from "./CardParts";
import {
  filterCardsForProject,
  catalogProjects,
  projectRepositories,
  repositoryReason,
  type CockpitProject,
  isStrayCard,
} from "./projectRoute";

type Draft = {
  title: string;
  acceptance: string;
  status: CardStatus;
  priority: string;
  tier: string;
  assignee: string;
  milestone: string;
};

const EMPTY_DRAFT: Draft = {
  title: "",
  acceptance: "",
  status: "backlog",
  priority: "",
  tier: "",
  assignee: "",
  milestone: "",
};

const draftOf = (c: Card): Draft => ({
  title: c.title,
  acceptance: c.acceptance_criteria.join("\n"),
  status: c.status,
  priority: String(c.priority),
  tier: c.tier ?? "",
  assignee: c.assignee ?? "",
  milestone: c.milestone ?? "",
});

// One acceptance criterion per line; blank lines dropped.
const criteria = (s: string): string[] =>
  s
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);

const nullable = (s: string): string | null => s.trim() || null;

const fieldsOf = (d: Draft) => ({
  title: d.title.trim(),
  acceptance_criteria: criteria(d.acceptance),
  status: d.status,
  tier: (nullable(d.tier) as CardTier | null) ?? null,
  assignee: nullable(d.assignee),
  milestone: nullable(d.milestone),
  ...(d.priority.trim() ? { priority: Number(d.priority) } : {}),
});

const changedFields = (before: CardPatch, after: CardPatch): CardPatch =>
  Object.fromEntries(
    Object.entries(after).filter(
      ([key, value]) => JSON.stringify(value) !== JSON.stringify(before[key as keyof CardPatch]),
    ),
  );

type CardTarget = { projectId: string; repositoryId: number | null };

function targetForProject(project: CockpitProject | undefined): CardTarget {
  const repositories = projectRepositories(project);
  return {
    projectId: project?.id ?? "",
    repositoryId: (repositories.find((repo) => repo.primary) ?? repositories[0])?.id ?? null,
  };
}

export default function BacklogView({
  reloadSignal,
  cardsSignal = 0,
  project,
  projects: suppliedProjects,
  defaultRepositoryId,
}: {
  reloadSignal: number;
  cardsSignal?: number;
  project?: CockpitProject | null | undefined;
  projects?: CockpitProject[];
  defaultRepositoryId?: number | null | undefined;
}) {
  const [filters, setFilters] = useState<CardFilters>({});
  const [query, setQuery] = useState("");
  // `create` = the new-card form; a card_key = that card's inline editor.
  // An open form holds the feed's re-read (#714): with a status filter, the card
  // being edited could leave the list and take its form with it.
  const [editing, setEditing] = useState<string | null>(null);
  const {
    cards, loading, error, notice, mutate, runStage, stopStage, reload, setError,
    pendingIssues, confirmPendingIssue,
  } = useCards(filters, reloadSignal, cardsSignal, editing !== null);
  const [connections, setConnections] = useState<GitConnections | null>(null);
  const [catalog, setCatalog] = useState<TenantProject[] | null>(null);
  const [targetError, setTargetError] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    fetchSettings()
      .then(async ({ tenant }) => {
        void fetchGitConnections(tenant).then(
          (git) => {
            if (active) setConnections(git);
          },
          () => {
            if (active) setConnections(null);
          },
        );
        const nextCatalog = suppliedProjects ? null : await fetchProjects(tenant);
        if (!active) return;
        if (nextCatalog) setCatalog(nextCatalog);
        setTargetError(null);
      })
      .catch((e: unknown) => {
        if (active && !suppliedProjects) {
          setCatalog(null);
          setTargetError(e instanceof Error ? e.message : String(e));
        }
      });
    return () => { active = false; };
  }, [reloadSignal, suppliedProjects]);
  const hrefOf = useMemo(() => issueUrlResolver(connections), [connections]);
  const loadedProjects = useMemo(
    () => (catalog === null ? null : catalogProjects(catalog, connections)),
    [catalog, connections],
  );
  const projects = suppliedProjects ?? loadedProjects ?? (project ? [project] : []);
  const defaultRepo = defaultRepositoryId ?? connections?.default_repository_id;

  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  // The form as it was opened: an edit sends only what differs from this (#730).
  const [opened, setOpened] = useState<{ draft: Draft; repositoryId: number | null }>({
    draft: EMPTY_DRAFT,
    repositoryId: null,
  });
  const [target, setTarget] = useState<CardTarget>({ projectId: "", repositoryId: null });
  const [explicitCreateTarget, setExplicitCreateTarget] = useState(false);
  const [busy, setBusy] = useState(false);

  const projectCards = filterCardsForProject(cards, project ?? null, defaultRepo, connections);
  const shown = projectCards.filter((c) => matchesQuery(c, query)).sort(byPriority);
  const activeProjects = projects.filter((candidate) => !candidate.archived);
  const editCard = cards.find((card) => card.card_key === editing);
  const selectedProject = activeProjects.find((candidate) => candidate.id === target.projectId);
  const needsRepository = !editCard?.issue_ref && !!target.projectId && target.repositoryId === null;

  function open(card: "create" | Card) {
    setEditing(card === "create" ? "create" : card.card_key);
    setDraft(card === "create" ? EMPTY_DRAFT : draftOf(card));
    const repoId = (card === "create" ? null : card.repository_id) ?? defaultRepo ?? null;
    if (card !== "create") setOpened({ draft: draftOf(card), repositoryId: repoId });
    const repoProject = activeProjects.find((candidate) =>
      repoId !== null && candidate.repositoryIds.includes(repoId),
    );
    if (card === "create" && project) {
      setTarget(targetForProject(project));
    } else {
      setTarget({ projectId: repoProject?.id ?? "", repositoryId: repoId });
    }
    setExplicitCreateTarget(card === "create" && project != null);
    setError(null);
  }

  async function save() {
    if (needsRepository) return;
    if (!draft.title.trim()) {
      setError("a card needs a title");
      return;
    }
    const fields = fieldsOf(draft);
    setBusy(true);
    try {
      if (editing === "create") {
        await createCard({
          ...fields,
          ...(explicitCreateTarget && target.repositoryId !== null
            ? { repository_id: target.repositoryId }
            : {}),
        });
        reload(); // a create changes the list, not one card — refetch
      } else if (editCard) {
        // Edits of an existing card go through the same optimistic path as a
        // board move, so a rejected PATCH rolls the row back.
        const patch: CardPatch = {
          ...changedFields(fieldsOf(opened.draft), fields),
          ...(!editCard.issue_ref && target.repositoryId !== opened.repositoryId
            ? { repository_id: target.repositoryId }
            : {}),
        };
        // The server refuses an empty PATCH (422).
        if (Object.keys(patch).length > 0) await mutate(editCard.card_key, patch);
      }
      setEditing(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  function targetFields(card?: Card) {
    if (card?.issue_ref) {
      const repo = projects
        .flatMap(projectRepositories)
        .find((candidate) => candidate.id === card.repository_id);
      // A partial list answers only for a pinned repository it holds (#743).
      const unknown =
        connections?.restricted &&
        issueCardRepository(connections, card)?.id !== card.repository_id;
      return (
        <p>
          Repository: {repo?.path ?? card.issue_ref.split("#")[0]} · Issue: {card.issue_ref}
          {!unknown && issueRepositoryUnregistered(connections, card) && (
            <strong>
              {" · "}
              {card.repository_id == null
                ? "No registered repository for this issue"
                : "Not this issue’s repository"}
              : plan, code and test are refused.
            </strong>
          )}
        </p>
      );
    }
    const repositories = projectRepositories(selectedProject);
    return (
      <>
        <div className="card-form__row">
          <label>
            Project
            <select
              className="card-select"
              value={target.projectId}
              disabled={busy}
              onChange={(e) => {
                const next = activeProjects.find((candidate) => candidate.id === e.target.value);
                setExplicitCreateTarget(next !== undefined);
                setTarget(next ? targetForProject(next) : {
                  projectId: "",
                  repositoryId: defaultRepo ?? null,
                });
              }}
            >
              <option value="">Tenant default</option>
              {activeProjects.map((candidate) => (
                <option key={candidate.id} value={candidate.id}>{candidate.name}</option>
              ))}
            </select>
          </label>
          <label>
            Repository
            <select
              className="card-select"
              value={repositories.length > 0 ? (target.repositoryId ?? "") : ""}
              disabled={busy || !repositories.length}
              onChange={(e) => {
                setExplicitCreateTarget(true);
                setTarget({ ...target, repositoryId: Number(e.target.value) });
              }}
            >
              {!repositories.length && (
                <option value="">{selectedProject ? "No connected repositories" : "Tenant default"}</option>
              )}
              {repositories.map((repo) => <option key={repo.id} value={repo.id}>{repo.path}</option>)}
            </select>
          </label>
        </div>
        {selectedProject?.repositoryIssues?.map(({ path, provider, reason }) => (
          <p className="col-empty" key={`${provider}:${path}:${reason}`}>
            {path}: {repositoryReason(reason)}
          </p>
        ))}
      </>
    );
  }

  async function remove(card: Card) {
    setBusy(true);
    try {
      await deleteCard(card.card_key);
      reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="page-head">
        <h1>Backlog</h1>
        <p>
          Every planning card, highest priority first. Create, edit, move, reprioritise and push a
          card into plan, code or test here — the same cards laid out by status live on the Planning
          board.
        </p>
      </div>

      <CardFilterBar query={query} onQuery={setQuery} filters={filters} onFilters={setFilters}>
        <button
          className="primary-btn"
          onClick={() => {
            open("create");
          }}
          disabled={
            editing === "create" ||
            project?.archived === true ||
            (suppliedProjects === undefined && loadedProjects === null)
          }
        >
          + New card
        </button>
      </CardFilterBar>

      <CardBanners error={error} notice={notice} />
      {targetError && <p className="banner banner--error">{targetError}</p>}

      {editing === "create" && (
        <CardForm
          draft={draft}
          onDraft={setDraft}
          busy={busy}
          targetFields={targetFields()}
          needsRepository={needsRepository}
          onSave={() => {
            void save();
          }}
          onCancel={() => {
            setEditing(null);
          }}
        />
      )}

      {loading ? (
        <p className="col-empty">Loading cards…</p>
      ) : shown.length === 0 ? (
        <p className="col-empty">
          {projectCards.length === 0
            ? "No cards yet — create the first one."
            : "Nothing matches the filter."}
        </p>
      ) : (
        <div className="backlog-list">
          {shown.map((card) =>
            editing === card.card_key ? (
              <CardForm
                key={card.card_key}
                draft={draft}
                onDraft={setDraft}
                busy={busy}
                targetFields={targetFields(card)}
                needsRepository={needsRepository}
                onSave={() => {
                  void save();
                }}
                onCancel={() => {
                  setEditing(null);
                }}
              />
            ) : (
              <CardBody
                key={card.card_key}
                card={card}
                busy={busy}
                issueHref={hrefOf(card)}
                unregistered={isStrayCard(card, connections)}
                pendingIssue={pendingIssues.get(card.card_key)}
                onConfirmIssueState={confirmPendingIssue}
                onMutate={(patch) => {
                  void mutate(card.card_key, patch);
                }}
                onStage={(action) => {
                  return runStage(card.card_key, action);
                }}
                onStop={(stage, markEnded) => stopStage(card, stage, markEnded)}
                onEdit={() => {
                  open(card);
                }}
                onDelete={() => {
                  void remove(card);
                }}
              />
            ),
          )}
        </div>
      )}
    </>
  );
}

// The create/edit form — one component for both, since the fields are identical.
function CardForm({
  draft,
  onDraft,
  busy,
  targetFields,
  needsRepository,
  onSave,
  onCancel,
}: {
  draft: Draft;
  onDraft: (d: Draft) => void;
  busy: boolean;
  targetFields: React.ReactNode;
  needsRepository: boolean;
  onSave: () => void;
  onCancel: () => void;
}) {
  const set = (k: keyof Draft, v: string) => {
    onDraft({ ...draft, [k]: v });
  };
  return (
    <form
      className="card-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave();
      }}
    >
      <input
        className="card-input"
        placeholder="Title"
        value={draft.title}
        autoFocus
        onChange={(e) => {
          set("title", e.target.value);
        }}
        aria-label="Card title"
      />
      <textarea
        className="card-input card-textarea"
        placeholder="Acceptance criteria — one per line"
        rows={3}
        value={draft.acceptance}
        onChange={(e) => {
          set("acceptance", e.target.value);
        }}
        aria-label="Acceptance criteria"
      />
      {targetFields}
      <div className="card-form__row">
        <select
          className="card-select"
          value={draft.status}
          onChange={(e) => {
            set("status", e.target.value);
          }}
          aria-label="Status"
        >
          {CARD_STATUSES.map((s) => (
            <option key={s.key} value={s.key}>
              {s.label}
            </option>
          ))}
        </select>
        <select
          className="card-select"
          value={draft.tier}
          onChange={(e) => {
            set("tier", e.target.value);
          }}
          aria-label="Tier"
        >
          <option value="">no tier</option>
          {CARD_TIERS.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
        <input
          className="card-input card-input--sm"
          type="number"
          min={0}
          placeholder="priority"
          value={draft.priority}
          onChange={(e) => {
            set("priority", e.target.value);
          }}
          aria-label="Priority"
        />
        <input
          className="card-input card-input--sm"
          placeholder="assignee"
          value={draft.assignee}
          onChange={(e) => {
            set("assignee", e.target.value);
          }}
          aria-label="Assignee"
        />
        <input
          className="card-input card-input--sm"
          placeholder="milestone"
          value={draft.milestone}
          onChange={(e) => {
            set("milestone", e.target.value);
          }}
          aria-label="Milestone"
        />
      </div>
      <div className="card-form__actions">
        <button className="primary-btn" type="submit" disabled={busy || needsRepository}>
          {busy ? "Saving…" : "Save"}
        </button>
        <button className="card-btn" type="button" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
      </div>
    </form>
  );
}
