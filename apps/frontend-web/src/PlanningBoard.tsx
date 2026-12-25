// Planning board — the same cards as the Backlog, laid out as a Kanban whose
// columns are the card STATUSES (RFC-0019 Phase 1, #302). Moving a card between
// columns PATCHes `status`; the ▲/▼ nudges PATCH `priority`. Both go through the
// shared optimistic-with-rollback path in cards.ts.
//
// This is the PLANNING axis. Board.tsx is the PARR pipeline (plan → code → test
// execution stages) and is a different view over different data.
import { useState, type CSSProperties } from "react";
import type { CardFilters, GitConnections } from "./api";
import {
  byPriority,
  CARD_STATUSES,
  matchesQuery,
  syncSummary,
  useCards,
  useIssueUrl,
} from "./cards";
import { CardBanners, CardBody, CardFilterBar } from "./CardParts";
import { filterCardsForProject, type CockpitProject, isStrayCard } from "./projectRoute";

export default function PlanningBoard({
  reloadSignal,
  cardsSignal,
  project,
  defaultRepositoryId,
  connections,
}: {
  reloadSignal: number;
  cardsSignal?: number;
  project?: CockpitProject | null | undefined;
  defaultRepositoryId?: number | null | undefined;
  connections?: GitConnections | null | undefined;
}) {
  // Status is the column here, so it is never a server-side filter on this view.
  const [filters, setFilters] = useState<CardFilters>({});
  const [query, setQuery] = useState("");
  const {
    cards, loading, error, notice, mutate, runStage, stopStage, importing, importIssues, syncState,
    pendingIssues, confirmPendingIssue,
  } = useCards(filters, reloadSignal, cardsSignal);
  const hrefOf = useIssueUrl();

  const projectCards = filterCardsForProject(cards, project ?? null, defaultRepositoryId, connections);
  const shown = projectCards.filter((c) => matchesQuery(c, query)).sort(byPriority);
  const scopedSync = syncState && project ? {
    ...syncState,
    repositories: syncState.repositories.filter((repo) => project.repositoryIds.includes(repo.repository_id ?? defaultRepositoryId ?? -1)),
  } : syncState;
  // Amber only when EVERY connected repository has gone stale, or the poll is off:
  // a single lagging repository is a caveat in the text, not an alarm on the board.
  const stale =
    scopedSync !== null &&
    (!scopedSync.poll.enabled ||
      (scopedSync.repositories.length > 0 && scopedSync.repositories.every((r) => r.stale)));

  return (
    <>
      <div className="page-head">
        <h1>Planning board</h1>
        <p>
          Cards by planning status — move a card with its status control, reorder it with ▲/▼, and
          push it into plan, code or test (or all three) with its stage buttons. Every change is
          written straight through to the card API.
        </p>
        {/* How current the board is, beside the control that makes it current
            (#374). The board reconciles itself on a background poll, so this line
            exists to answer "can I trust what I am looking at?" — a stale board
            used to look identical to a fresh one. */}
        <div className="card-sync">
          <span
            className={`card-sync__age${stale ? " card-sync__age--stale" : ""}`}
            title="Issues are imported by a background poll, not a webhook — the board is never live."
          >
            {syncSummary(scopedSync)}
          </span>
          <button
            className="card-btn"
            type="button"
            onClick={() => {
              void importIssues();
            }}
            disabled={importing}
            title="Read the connected repositories' issues now, without waiting for the poll"
          >
            {importing ? "Syncing…" : "Sync now"}
          </button>
        </div>
      </div>

      <CardFilterBar
        query={query}
        onQuery={setQuery}
        filters={filters}
        onFilters={setFilters}
        hideStatus
      />

      <CardBanners error={error} notice={notice} />

      <section
        className="board"
        aria-label="Planning board"
        style={{ "--board-cols": CARD_STATUSES.length } as CSSProperties}
      >
        {CARD_STATUSES.map((col) => {
          const column = shown.filter((c) => c.status === col.key);
          return (
            <div className={`column column--card-${col.cls}`} key={col.key}>
              <div className="column-head">
                <span className="column-dot" />
                <span className="column-title">{col.label}</span>
                <span className="column-count">{column.length}</span>
              </div>
              <div className="column-body">
                {column.length === 0 ? (
                  <p className="col-empty">{loading ? "Loading…" : "Empty"}</p>
                ) : (
                  column.map((card) => (
                    <CardBody
                      key={card.card_key}
                      card={card}
                      busy={false}
                      compact={col.key === "done"}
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
                    />
                  ))
                )}
              </div>
            </div>
          );
        })}
      </section>
    </>
  );
}
