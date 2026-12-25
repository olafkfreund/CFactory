"""A one-off import never binds cards to another repository (#725)."""

from cfactory.card_intake import dispatch_card, dispatch_stage, start_sequence
from cfactory.card_scope import effective_repository_id
from cfactory.cards import (
    CardCreate,
    CardStore,
    GitConnectionCreate,
    GitRepositoryCreate,
)
from cfactory.config import Settings
from cfactory.issue_import import import_issues
from cfactory.models import Stage
from test_issue_import import _TEST_TOKEN, FakeHost

_API = "https://gh.test"
_REFUSED = "issue_repository_not_registered"


def _setup(tmp_path):
    store = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")
    settings = Settings(github_token=_TEST_TOKEN, github_api_url=_API)
    connection = store.create_connection(GitConnectionCreate(provider="github", base_url=_API))
    repo = store.create_repository(
        connection.id, GitRepositoryCreate(project="acme/product", aifactory_project_id="prod")
    )
    return store, settings, connection, repo


def _import(store, settings, **kwargs):
    host = FakeHost()
    result = import_issues(store, settings=settings, transport=host.transport(), **kwargs)
    assert result["ok"] and result["imported"] == 2, result
    return sorted(store.list(), key=lambda c: c.issue_ref)[0]


def _ready(store, card):
    return store.update(card.card_key, {"tier": "low", "status": "ready"})


def _nothing_sent():
    return FakeHost().transport()


def test_unregistered_import_is_not_bound_and_every_stage_is_refused(tmp_path):
    store, settings, _, _ = _setup(tmp_path)
    card = _import(store, settings, project="acme/website")
    assert (card.repository_id, card.project_id) == (None, None)

    card = _ready(store, card)
    host = FakeHost()
    kwargs = {"settings": settings, "transport": host.transport()}
    for stage in (Stage.PLAN, Stage.CODE):
        assert dispatch_stage(store, card, stage, **kwargs)["refused"] == _REFUSED
    assert start_sequence(store, card, **kwargs)["refused"] == _REFUSED
    assert store.get(card.card_key).stage_runs == {}
    assert dispatch_card(store, card, **kwargs)["refused"] == _REFUSED
    assert store.get(card.card_key).status == "blocked"
    assert not host.requests


def test_repository_id_with_another_project_is_not_bound(tmp_path):
    store, settings, _, repo = _setup(tmp_path)
    card = _import(store, settings, repository_id=repo.id, project="acme/website")
    assert (card.repository_id, card.project_id) == (None, None)


def test_registering_the_repository_later_lifts_the_refusal(tmp_path):
    store, settings, connection, _ = _setup(tmp_path)
    card = _ready(store, _import(store, settings, project="acme/website"))
    web = store.create_repository(
        connection.id, GitRepositoryCreate(project="acme/website", aifactory_project_id="web")
    )
    assert store.git_target_for_card(card, settings).repository_id == web.id
    result = dispatch_stage(store, card, Stage.CODE, settings=settings, transport=_nothing_sent())
    assert result.get("refused") != _REFUSED


def test_a_card_already_bound_to_the_default_is_refused(tmp_path):
    store, settings, _, repo = _setup(tmp_path)
    card = _ready(store, _import(store, settings, project="acme/website"))
    card = store.update(card.card_key, {"repository_id": repo.id})
    result = dispatch_stage(store, card, Stage.CODE, settings=settings, transport=_nothing_sent())
    assert result["refused"] == _REFUSED

    # A build finished before this rule: ``test`` is refused for the repository too.
    store.update_stage_runs(
        card.card_key, lambda _: ({"code": {"status": "done"}}, {"correlation_key": "task-1"})
    )
    card, host = store.get(card.card_key), FakeHost()
    result = dispatch_stage(store, card, Stage.TEST, settings=settings, transport=host.transport())
    assert result["refused"] == _REFUSED
    assert not host.requests


def test_spaces_around_the_issue_path_do_not_refuse_the_card(tmp_path):
    store, settings, _, _ = _setup(tmp_path)
    card = _ready(store, store.create(CardCreate(title="t", issue_ref=" acme/product #7")))
    result = dispatch_stage(store, card, Stage.CODE, settings=settings, transport=_nothing_sent())
    assert result.get("refused") != _REFUSED


def test_a_differently_cased_path_is_the_same_repository(tmp_path):
    store, settings, _, repo = _setup(tmp_path)
    card = _import(store, settings, project="Acme/Product")
    assert (card.repository_id, card.project_id) == (repo.id, "prod")


def test_an_intake_project_still_belongs_to_its_repository(tmp_path):
    store, settings, connection, _ = _setup(tmp_path)
    repo = store.create_repository(
        connection.id,
        GitRepositoryCreate(
            project="acme/app", intake_project="acme/tracker", aifactory_project_id="app"
        ),
    )
    card = _ready(store, _import(store, settings, repository_id=repo.id))
    assert card.repository_id == repo.id
    result = dispatch_stage(store, card, Stage.CODE, settings=settings, transport=_nothing_sent())
    assert result.get("refused") != _REFUSED


def _not_refused(store, settings, card):
    card = _ready(store, card)
    result = dispatch_stage(store, card, Stage.CODE, settings=settings, transport=_nothing_sent())
    return result.get("refused") != _REFUSED


def test_a_second_repository_is_found_in_any_letter_case(tmp_path):
    store, settings, connection, _ = _setup(tmp_path)
    repo = store.create_repository(
        connection.id, GitRepositoryCreate(project="acme/app", aifactory_project_id="app")
    )
    card = _import(store, settings, project="Acme/App")
    assert card.repository_id == repo.id
    assert _not_refused(store, settings, card)


def test_a_second_repositorys_intake_project_binds_to_it(tmp_path):
    store, settings, connection, _ = _setup(tmp_path)
    repo = store.create_repository(
        connection.id,
        GitRepositoryCreate(
            project="acme/app", intake_project="acme/tracker", aifactory_project_id="app"
        ),
    )
    card = _import(store, settings, project="acme/tracker")
    assert (card.repository_id, card.project_id) == (repo.id, "app")
    assert _not_refused(store, settings, card)


def test_an_intake_project_two_repositories_share_binds_to_neither(tmp_path):
    store, settings, connection, _ = _setup(tmp_path)
    for name in ("app", "lib"):
        store.create_repository(
            connection.id,
            GitRepositoryCreate(project=f"acme/{name}", intake_project="acme/tracker"),
        )
    card = _import(store, settings, project="acme/tracker")
    assert card.repository_id is None
    assert not _not_refused(store, settings, card)


def test_a_work_item_project_still_belongs_to_its_repository(tmp_path):
    store, settings, _, _ = _setup(tmp_path)
    board = store.create_connection(
        GitConnectionCreate(provider="gitlab", base_url="https://gitlab.test")
    )
    mixed = store.create_connection(
        GitConnectionCreate(provider="github", work_item_connection_id=board.id)
    )
    repo = store.create_repository(
        mixed.id,
        GitRepositoryCreate(
            project="acme/app", work_item_project="acme/board", aifactory_project_id="app"
        ),
    )
    card = store.create(CardCreate(title="t", repository_id=repo.id))
    card = store.update(card.card_key, {"issue_ref": "acme/board#1"})
    assert _not_refused(store, settings, card)


def test_an_unpinned_card_is_attributed_like_dispatch_resolves_it(tmp_path):
    """Letter case and an intake project count for the grants check too."""
    store, _, connection, _ = _setup(tmp_path)
    repo = store.create_repository(
        connection.id,
        GitRepositoryCreate(
            project="acme/app", intake_project="acme/tracker", aifactory_project_id="app"
        ),
    )
    for ref in ("Acme/App#7", "acme/tracker#7"):
        card = store.create(CardCreate(title="c", issue_ref=ref))
        unpinned = card.model_copy(update={"repository_id": None})
        assert effective_repository_id(store, unpinned) == repo.id
