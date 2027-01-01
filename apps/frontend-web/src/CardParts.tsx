// The card chrome the Backlog list and the planning Kanban board share
// (RFC-0019 Phase 1, #302): the filter bar and the card body with its move /
// reprioritise controls. Split from cards.ts so this file exports components
// only (react-refresh) and the two views hold nothing but their own layout.
import { useId, useState, type ReactNode } from "react";
import { fetchCardComments } from "./api";
import type {
  Card,
  CardComment,
  CardFilters,
  CardPatch,
  CardStage,
  CardStatus,
  PendingIssueState,
  StageRun,
} from "./api";
import {
  CARD_STAGE_ACTIONS,
  CARD_STAGES,
  CARD_STATUSES,
  CARD_TIERS,
  peek,
  relativeAge,
  stageBlocker,
  type StageAction,
} from "./cards";
import Markdown from "./Markdown";

/**
 * The filter bar both views share: a free-text query plus the server-side
 * status/tier/assignee/milestone filters. `hideStatus` drops the status filter
 * on the Kanban board, where status IS the column.
 */
export function CardFilterBar({
  query,
  onQuery,
  filters,
  onFilters,
  hideStatus,
  children,
}: {
  query: string;
  onQuery: (q: string) => void;
  filters: CardFilters;
  onFilters: (f: CardFilters) => void;
  hideStatus?: boolean;
  children?: ReactNode;
}) {
  const set = (k: keyof CardFilters, v: string) => {
    onFilters({ ...filters, [k]: v || undefined });
  };
  return (
    <div className="rt-toolbar board-toolbar">
      <input
        className="board-search"
        type="search"
        placeholder="Filter by key, title, assignee…"
        value={query}
        onChange={(e) => {
          onQuery(e.target.value);
        }}
        aria-label="Filter cards"
      />
      {!hideStatus && (
        <select
          className="card-select"
          value={filters.status ?? ""}
          onChange={(e) => {
            set("status", e.target.value);
          }}
          aria-label="Filter by status"
        >
          <option value="">status: any</option>
          {CARD_STATUSES.map((s) => (
            <option key={s.key} value={s.key}>
              {s.label}
            </option>
          ))}
        </select>
      )}
      <select
        className="card-select"
        value={filters.tier ?? ""}
        onChange={(e) => {
          set("tier", e.target.value);
        }}
        aria-label="Filter by tier"
      >
        <option value="">tier: any</option>
        {CARD_TIERS.map((t) => (
          <option key={t} value={t}>
            {t}
          </option>
        ))}
      </select>
      <input
        className="card-input card-input--sm"
        placeholder="assignee"
        value={filters.assignee ?? ""}
        onChange={(e) => {
          set("assignee", e.target.value);
        }}
        aria-label="Filter by assignee"
      />
      <input
        className="card-input card-input--sm"
        placeholder="milestone"
        value={filters.milestone ?? ""}
        onChange={(e) => {
          set("milestone", e.target.value);
        }}
        aria-label="Filter by milestone"
      />
      <span className="board-toolbar-spacer" />
      {children}
    </div>
  );
}

/**
 * The error + notice banners both views show above their cards.
 *
 * One component rather than a copy per view: a refusal and a "that stage was
 * skipped" notice are different things and must not read the same, so keeping the
 * pair together is what stops one view rendering only half of them.
 */
export function CardBanners({ error, notice }: { error?: string | null; notice?: string | null }) {
  return (
    <>
      {error && <div className="banner banner--error">{error}</div>}
      {notice && <div className="banner banner--info">{notice}</div>}
    </>
  );
}

/**
 * The plan / code / test / run-all buttons (RFC-0020 §3.7).
 *
 * Rendered inside `CardBody`, so the Backlog list and the Kanban board get them
 * from the same place — the alternative was the same four buttons written twice
 * and drifting.
 *
 * A button is disabled when the backend WOULD refuse it, with the reason as its
 * title (see `stageBlocker`); each stage also shows what its dispatch record
 * currently says, so "already running" and "already done" are visible rather than
 * merely implied by a greyed-out button.
 */
export function CardStageActions({
  card,
  busy,
  onStage,
  onStop,
}: {
  card: Card;
  busy: boolean;
  onStage: (action: StageAction) => Promise<void>;
  onStop?: ((stage: CardStage, markEnded?: boolean) => Promise<void>) | undefined;
}) {
  // #713: the press is unanswered; no second one from here.
  const [sending, setSending] = useState<StageAction | null>(null);
  const running = CARD_STAGES.find((s) => {
    const run = card.stage_runs[s];
    return run?.run_id && (run.status === "dispatched" || run.status === "stopping");
  });
  // #696: a stop the factory has not confirmed, or a stopped run it reported ended.
  const unconfirmed = CARD_STAGES.find((s) => {
    const run = card.stage_runs[s];
    return (
      s !== "plan" &&
      run?.run_id &&
      // Only a test run can be marked without the factory's report.
      ((s === "test" && run.status === "stopping") ||
        (run.status === "stopped" && Boolean(run.ended)))
    );
  });
  return (
    <div className="card-pl__stages" role="group" aria-label={`Stage actions for ${card.card_key}`}>
      {CARD_STAGE_ACTIONS.map(({ key, label, hint }) => {
        const blocked = stageBlocker(card, key);
        const state = key === "run" ? undefined : card.stage_runs[key]?.status;
        return (
          <button
            key={key}
            className={`card-btn card-btn--stage${state ? ` card-btn--stage-${state}` : ""}`}
            disabled={busy || sending !== null || blocked !== null}
            aria-busy={sending === key}
            title={blocked ?? hint}
            aria-label={`${label} ${card.card_key}`}
            onClick={() => {
              setSending(key);
              void onStage(key).finally(() => {
                setSending(null);
              });
            }}
          >
            {sending === key ? `${label}…` : label}
            {state && <span className="card-stage-dot" aria-hidden="true" />}
          </button>
        );
      })}
      {onStop && unconfirmed && (
        <StopControl
          key={`ended-${String(card.stage_runs[unconfirmed]?.run_id)}`}
          cardKey={card.card_key}
          stage={unconfirmed}
          ended={(card.stage_runs[unconfirmed] as StageRun | undefined)?.ended ?? ""}
          busy={busy}
          onStop={onStop}
          markEnded
        />
      )}
      {onStop && running && (
        <StopControl
          key={String(card.stage_runs[running]?.run_id)}
          cardKey={card.card_key}
          stage={running}
          busy={busy}
          onStop={onStop}
        />
      )}
    </div>
  );
}

/** Stop the running stage, asked twice like the other destructive buttons. */
function StopControl({
  cardKey,
  stage,
  busy,
  onStop,
  markEnded,
  ended,
}: {
  cardKey: string;
  stage: CardStage;
  busy: boolean;
  markEnded?: boolean;
  ended?: string;
  onStop: (stage: CardStage, markEnded?: boolean) => Promise<void>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [sending, setSending] = useState(false);
  const hint = useId();
  if (!confirming) {
    return (
      <button
        className="card-btn card-btn--danger"
        type="button"
        disabled={busy || sending}
        aria-label={
          markEnded ? `Mark ${stage} of ${cardKey} ended` : `Stop ${stage} of ${cardKey}`
        }
        onClick={() => {
          setConfirming(true);
        }}
      >
        {markEnded ? `Mark ${stage} ended` : `Stop ${stage}`}
      </button>
    );
  }
  return (
    <>
      <span id={hint}>
        {!markEnded
          ? stage === "plan"
            ? "The PFactory session is discarded. Planning again starts a new one."
            : "The stage may need to be run again."
          : ended
            ? `The factory reported this run as ${ended}. The stage takes that result.`
            : "The factory did not confirm the end; the run may still go on. Only confirm if you checked in the factory that it is over."}
      </span>
      <button
        className="card-btn card-btn--danger"
        type="button"
        aria-describedby={hint}
        disabled={busy}
        onClick={() => {
          setConfirming(false);
          setSending(true);
          void onStop(stage, markEnded).finally(() => {
            setSending(false);
          });
        }}
      >
        {markEnded ? "Confirm ended" : "Confirm stop"}
      </button>
      <button
        className="card-btn"
        type="button"
        onClick={() => {
          setConfirming(false);
        }}
      >
        {markEnded ? "Cancel" : "Keep running"}
      </button>
    </>
  );
}

/**
 * The imported issue body plus acceptance criteria, collapsed (#213).
 *
 * `<details>` rather than a `useState` toggle: the collapse is the platform's, so
 * it is keyboard-operable and screen-reader-announced without any code, and
 * `CardBody` stays a pure function of its props. Markdown goes through the shared
 * `Markdown` component, which renders React nodes and never HTML — issue bodies
 * are third-party text and must not be able to inject markup.
 */
function CardDetails({ card }: { card: Card }) {
  const body = card.description?.trim() ?? "";
  const acs = card.acceptance_criteria;
  if (!body && acs.length === 0) return null;
  return (
    <details className="card-pl__body">
      <summary className="card-pl__peek">
        <span className="card-pl__peek-text">
          {body ? peek(body) : `${String(acs.length)} acceptance criteria`}
        </span>
      </summary>
      <div className="card-pl__detail">
        {acs.length > 0 && (
          <>
            <div className="card-pl__detail-h">Acceptance criteria</div>
            <ul className="card-pl__ac">
              {acs.map((ac, i) => (
                <li key={i}>{ac}</li>
              ))}
            </ul>
          </>
        )}
        {body && <Markdown text={body} className="card-md" />}
      </div>
    </details>
  );
}

/** How a comment's timestamp reads on a card: date only, the thread is not a log. */
function commentDate(iso: string): string {
  const at = new Date(iso);
  return Number.isNaN(at.getTime()) ? "" : at.toLocaleDateString();
}

/**
 * The thread itself, once loaded.
 *
 * Its own component so it can be rendered — and asserted on — without driving a
 * disclosure open first, which the static-markup tests in this frontend have no
 * way to do. Comment bodies are third-party text and go through `Markdown`, which
 * emits React nodes and never `dangerouslySetInnerHTML`, with an http(s)
 * allowlist on every href: a `javascript:` URL in somebody's comment stays inert
 * text rather than becoming a clickable one.
 */
export function CommentThread({ comments }: { comments: CardComment[] }) {
  return (
    <>
      {comments.map((comment) => (
        <article className="card-comment" key={comment.comment_id}>
          <div className="card-comment__head">
            <span className="card-comment__author">@{comment.author}</span>
            <span className="card-comment__when">{commentDate(comment.created_at)}</span>
          </div>
          <Markdown text={comment.body} className="card-md" />
        </article>
      ))}
    </>
  );
}

/**
 * The imported issue DISCUSSION, collapsed (Factory#375).
 *
 * Collapsed for the same reason the body peek is: a 46-card backlog where every
 * card renders a full comment thread is worse than the board that had no comments
 * at all. `<details>` again rather than a `useState` toggle for the open state —
 * the platform's collapse is keyboard-operable and screen-reader-announced for
 * free.
 *
 * The bodies are fetched ON FIRST OPEN, not with the list: the card already
 * carries `comment_count`, which is all that is needed to decide whether to offer
 * the affordance, and shipping every thread with every board load is the payload
 * this design exists to avoid. Fetched once and kept — reopening does not re-ask.
 *
 * Nothing renders when the count is zero, so an issue with no discussion adds no
 * chrome. That is deliberately keyed on the COUNT and not on `comments_synced_at`:
 * a card whose thread failed to download has nothing to show either, and inventing
 * an "unknown" badge on every un-synced card would be noise on a board that is
 * simply mid-backfill.
 *
 * Comment bodies are third-party text and go through `Markdown`, which emits
 * React nodes and never `dangerouslySetInnerHTML`, with an http(s) allowlist on
 * every href — so a `javascript:` URL in somebody's comment stays inert text.
 */
function CardComments({ card }: { card: Card }) {
  const [comments, setComments] = useState<CardComment[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (card.comment_count === 0) return null;
  const load = () => {
    if (comments || error) return;
    fetchCardComments(card.card_key)
      .then((thread) => {
        setComments(thread.comments);
      })
      .catch((e: unknown) => {
        setError(e instanceof Error ? e.message : "could not load the discussion");
      });
  };
  return (
    <details className="card-pl__comments" onToggle={load}>
      <summary className="card-pl__peek">
        <span className="card-pl__peek-text">
          {card.comment_count} {card.comment_count === 1 ? "comment" : "comments"}
        </span>
      </summary>
      <div className="card-pl__detail">
        {error && <div className="banner banner--error">{error}</div>}
        {!comments && !error && <div className="card-pl__comment-wait">Loading the discussion…</div>}
        {comments && <CommentThread comments={comments} />}
      </div>
    </details>
  );
}

/**
 * The card body both views render: key, title, the collapsed issue body and
 * acceptance criteria, tier / assignee / milestone / label / issue chips, the two
 * mutation affordances — a status `<select>` (move) and ▲/▼ priority nudges
 * (reprioritise) — and, when `onStage` is supplied, the plan / code / test /
 * run-all stage actions.
 *
 * `issueHref` is passed in rather than derived here: the host lives on the
 * connection this card's repository is reached through, and the whole
 * repository-to-host map is one fetch for the list rather than one per card (see
 * `issueUrlResolver`). Null means the host is unknown or the provider's URL shape
 * is not derivable, and the ref renders as text instead.
 *
 * ponytail: keyboard-first controls rather than drag-and-drop. They are
 * accessible for free and hit both PATCH paths; DnD can be layered on top of
 * the same `onMutate` callback later if it's actually asked for.
 */
export function CardBody({
  card,
  busy,
  compact = false,
  issueHref,
  unregistered,
  pendingIssue,
  onConfirmIssueState,
  onMutate,
  onStage,
  onStop,
  onEdit,
  onDelete,
}: {
  card: Card;
  busy: boolean;
  compact?: boolean | undefined;
  // `| undefined` throughout: callers forward these from optional state and
  // hand over an explicit undefined, which exactOptionalPropertyTypes treats as
  // distinct from omitting the prop.
  issueHref?: string | null | undefined;
  unregistered?: boolean | undefined;
  pendingIssue?: PendingIssueState | undefined;
  onConfirmIssueState?: ((pending: PendingIssueState) => Promise<void>) | undefined;
  onMutate: (patch: CardPatch) => void;
  onStage?: ((action: StageAction) => Promise<void>) | undefined;
  onStop?: ((stage: CardStage, markEnded?: boolean) => Promise<void>) | undefined;
  onEdit?: (() => void) | undefined;
  onDelete?: (() => void) | undefined;
}) {
  const [confirming, setConfirming] = useState(false);
  const provider = issueHref?.includes("/-/issues/")
    ? "GitLab"
    : issueHref
      ? "GitHub"
      : "the issue tracker";
  const confirm =
    pendingIssue && pendingIssue.issue_ref === card.issue_ref && onConfirmIssueState ? (
      <button
        className="card-btn"
        type="button"
        disabled={busy || confirming}
        onClick={() => {
          setConfirming(true);
          void onConfirmIssueState(pendingIssue).finally(() => {
            setConfirming(false);
          });
        }}
      >
        {pendingIssue.wanted === "closed" ? `Close issue on ${provider}?` : "Reopen issue?"}
      </button>
    ) : null;
  if (compact) {
    return (
      <article className={`card-pl f-card card-pl--compact ${busy ? "card-pl--busy" : ""}`}>
        <div className="card-pl__head">
          <span className="wi-key" title={card.card_key}>
            {card.card_key}
          </span>
          <span className="card-pl__prio mono" title={card.updated_at}>
            {relativeAge(card.updated_at)}
          </span>
        </div>
        <div className="card-pl__title">{card.title}</div>
        <div className="card-pl__actions">
          <select
            className="card-select card-select--move"
            value={card.status}
            disabled={busy}
            onChange={(e) => {
              onMutate({ status: e.target.value as CardStatus });
            }}
            aria-label={`Status of ${card.card_key}`}
          >
            {CARD_STATUSES.map((s) => (
              <option key={s.key} value={s.key}>
                {s.label}
              </option>
            ))}
          </select>
          {confirm}
        </div>
      </article>
    );
  }
  return (
    <article className={`card-pl f-card ${busy ? "card-pl--busy" : ""}`}>
      <div className="card-pl__head">
        <span className="wi-key" title={card.card_key}>
          {card.card_key}
        </span>
        <span className="card-pl__prio mono" title="Priority — lower sorts higher">
          P{card.priority}
        </span>
      </div>
      <div className="card-pl__title">{card.title}</div>
      <CardDetails card={card} />
      <CardComments card={card} />
      <div className="card-pl__chips">
        {card.tier && <span className={`card-tier card-tier--${card.tier}`}>{card.tier}</span>}
        {card.issue_state && (
          <span
            className={`card-chip card-chip--state-${card.issue_state}`}
            title={`Issue state on the git host: ${card.issue_state}`}
          >
            {card.issue_state}
          </span>
        )}
        {card.issue_ref &&
          (issueHref ? (
            <a
              className="card-chip card-chip--issue"
              href={issueHref}
              target="_blank"
              rel="noreferrer noopener"
              title={`Open ${card.issue_ref} on the git host`}
            >
              {card.issue_ref} ↗
            </a>
          ) : (
            <span
              className="card-chip"
              title="No link — this board's git host is not configured, or its issue URLs are not derivable"
            >
              {card.issue_ref}
            </span>
          ))}
        {unregistered && (
          <span className="card-chip" title="Register the issue's repository in Settings > Git integration">
            No registered repository
          </span>
        )}
        {card.assignee && <span className="card-chip">@{card.assignee}</span>}
        {card.milestone && <span className="card-chip">◇ {card.milestone}</span>}
        {card.labels.map((label) => (
          <span className="card-chip card-chip--label" key={label}>
            {label}
          </span>
        ))}
        {card.acceptance_criteria.length > 0 && (
          <span className="card-chip" title={card.acceptance_criteria.join("\n")}>
            {card.acceptance_criteria.length} AC
          </span>
        )}
        {card.correlation_key && (
          <span className="card-chip card-chip--live" title="In the factory">
            ⟳ {card.correlation_key}
          </span>
        )}
        {CARD_STAGES.filter((s) => card.stage_runs[s]).map((s) => {
          const run = card.stage_runs[s];
          if (!run) return null;
          return (
            <span
              key={s}
              className={`card-chip card-stage-chip card-stage-chip--${run.status}`}
              title={typeof run.detail === "string" && run.detail ? `${s}: ${run.status} (${run.detail})` : `${s}: ${run.status}`}
            >
              {s} · {run.status}
              {run.status === "stopped" && run.marked_ended === true && " · marked ended, not confirmed"}
              {run.reran === true && " · re-ran the earlier snapshot"}
              {s === "plan" && run.status === "dispatched" && typeof run.detail === "string" && run.detail && ` · ${run.detail}`}
              {run.status === "dispatched" && typeof run.waits_for === "string" && ` · ${run.waits_for}`}
              {run.status === "failed" &&
                typeof run.detail === "string" &&
                run.detail.startsWith("verify_failed_tests_rejected: ") &&
                ` · ${run.detail.slice(run.detail.indexOf(": ") + 2)} · Done accepts`}
            </span>
          );
        })}
      </div>
      <div className="card-pl__actions">
        <select
          className="card-select card-select--move"
          value={card.status}
          disabled={busy}
          onChange={(e) => {
            onMutate({ status: e.target.value as CardStatus });
          }}
          aria-label={`Status of ${card.card_key}`}
        >
          {CARD_STATUSES.map((s) => (
            <option key={s.key} value={s.key}>
              {s.label}
            </option>
          ))}
        </select>
        <button
          className="card-btn"
          disabled={busy}
          onClick={() => {
            onMutate({ priority: Math.max(0, card.priority - 1) });
          }}
          title="Raise priority"
          aria-label={`Raise priority of ${card.card_key}`}
        >
          ▲
        </button>
        <button
          className="card-btn"
          disabled={busy}
          onClick={() => {
            onMutate({ priority: card.priority + 1 });
          }}
          title="Lower priority"
          aria-label={`Lower priority of ${card.card_key}`}
        >
          ▼
        </button>
        {confirm}
        {onEdit && (
          <button className="card-btn" disabled={busy} onClick={onEdit}>
            Edit
          </button>
        )}
        {onDelete && (
          <button
            className="card-btn card-btn--danger"
            disabled={busy}
            onClick={onDelete}
            aria-label={`Delete ${card.card_key}`}
          >
            Delete
          </button>
        )}
      </div>
      {onStage && <CardStageActions card={card} busy={busy} onStage={onStage} onStop={onStop} />}
    </article>
  );
}
