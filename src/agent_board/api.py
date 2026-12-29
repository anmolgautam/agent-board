"""JSON route adapters for the Store's public pilot operations."""

from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
import hashlib
import json
import re
from time import monotonic
from typing import cast

from .errors import InvalidInput, NotFound, WrongRepo
from . import store_attachments, store_chat_owner, store_grants, store_repo, store_review, store_review_withdraw, store_roles
from .store_repo import Repository
from .store import Agent, Store
from .store_presence import PresenceActivity
from .store_records import Event, MoveSnapshot, OpKey, Replayed, arm_op_key
from .store_attachments import Prepared
from .store_common import MAX_PAGE_SIZE, _check_sequence, _id_number
from .store_identity import Session, canonical_name
from .agent_kinds import JoinName, canonical_kind


# Public Event.type values, including the coordinator event retained by v3 migration.
INBOX_EVENT_TYPES = frozenset({
    "pr.opened",
    "doc.create", "doc.update", "doc.restore", "doc.comment", "doc.resolve", "doc.review.request", "doc.review.verdict",
    "claim", "claim.lost", "coordinator.replaced", "decision.answer", "decision.ask",
    "lead.replaced", "pickup", "pickup.nudge", "post", "question.answer", "question.ask", "review.request",
    "claim.reclaimed", "state.stale", "takeover", "task.assign", "task.cancel", "task.create", "task.done", "task.move", "team.replaced", "verdict",
    "review.pool", "review.accept", "review.withdraw", "team.member", "task.grant",
})


def inbox_types(raw: str | None) -> list[str] | None:
    """Parse the public type filter shared by wait and bulk acknowledgment."""
    if raw is None:
        return None
    event_types = raw.split(",", MAX_PAGE_SIZE)
    _check_sequence(event_types)
    if any(event_type not in INBOX_EVENT_TYPES for event_type in event_types):
        raise InvalidInput()
    return event_types


def attach_event_metadata(store: Store, actor: str, rows: list[dict[str, object]]) -> None:
    """Add metadata only to returned events whose parents the agent can still read."""
    numbered = {_id_number(event_id, "e-"): row for row in rows if isinstance(event_id := row.get("id"), str)
                and re.fullmatch(r"e-[1-9][0-9]{0,18}", event_id)}
    if not numbered:
        return
    with store._read():
        for number, files in store_attachments.metadata(store._db, list(numbered)).items():
            try:
                store._authorize_event(actor, number)
            except NotFound:
                continue
            numbered[number]["attachments"] = [asdict(item) for item in files]


class _Fields:
    def __init__(
        self, values: dict[str, object], *,
        required: tuple[str, ...] = (), optional: tuple[str, ...] = (), arrays: tuple[str, ...] = (),
    ) -> None:
        if not set(required) <= values.keys() <= set(required + optional):
            raise InvalidInput()
        for name, value in values.items():
            if name in arrays:
                if not isinstance(value, list) or not all(_is_text(item) for item in value):
                    raise InvalidInput()
            elif not (value is None and name in optional) and not _is_text(value):
                raise InvalidInput()
        self._values = values

    def text(self, name: str) -> str:
        return cast(str, self._values[name])

    def optional(self, name: str) -> str | None:
        return cast(str | None, self._values.get(name))

    def array(self, name: str) -> list[str]:
        return cast(list[str], self._values.get(name, []))


def _is_text(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


_OP_KEY = re.compile(r"[!-~]{1,64}")


def _op_key(values: dict[str, object], actor: str, op: str, target: str, *,
            proof: Session | None = None) -> tuple[OpKey | None, dict[str, object]]:
    """Split an optional ``op_key`` from the fields and digest the rest canonically (sorted keys, no spaces)."""
    if "op_key" not in values:
        return None, values
    key = values["op_key"]
    if not isinstance(key, str) or _OP_KEY.fullmatch(key) is None:
        raise InvalidInput()
    rest = {name: value for name, value in values.items() if name != "op_key"}
    try:
        canonical = json.dumps({"op": op, "target": target, "args": rest}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    except (TypeError, ValueError, UnicodeEncodeError) as error:
        raise InvalidInput() from error
    return OpKey(actor, op, key, digest, proof=proof), rest


def _keyed(op_key: OpKey | None, call: Callable[[], Event], render: Callable[[Event], dict[str, object]], *,
           attachments: Sequence[Prepared] = ()) -> dict[str, object]:
    """Run one event-producing write once per key, replaying the stored result on a retry."""
    if op_key is None:
        return render(call())
    if attachments:
        # Uploads are not part of the digest; a keyed retry could otherwise hide a changed file.
        raise InvalidInput(reason="op_key_with_attachments")
    op_key.render = render
    try:
        with arm_op_key(op_key):
            return render(call())
    except Replayed as replay:
        return replay.result


def _repository(fields: _Fields, *, deadline: float | None = None) -> Repository:
    root, common = fields.optional("repo"), fields.optional("git_dir")
    if not root or not common:
        raise WrongRepo()
    repo = Repository.inspect(root, deadline=deadline)
    if repo.git_dir != common:
        raise WrongRepo()
    return repo


@dataclass(frozen=True)
class PreparedUp:
    """Validated startup arguments and unlocked repository probes."""

    fields: _Fields
    repository: Repository
    candidate: str | None


def prepare_up(values: dict[str, object]) -> PreparedUp:
    """Inspect the caller's repository and candidate branch outside the Store lock."""
    deadline = monotonic() + store_repo.PREFLIGHT_SECONDS
    fields = _Fields(values, required=("repo", "git_dir"),
                     optional=("channel", "current_branch", "branch", "kind", "name", "tool", "role", "focus"))
    repo = _repository(fields, deadline=deadline)
    if "current_branch" in values and fields.optional("current_branch") != repo.branch:
        raise InvalidInput()
    candidate = store_repo.working_branch(repo, fields.optional("branch"), deadline=deadline)
    return PreparedUp(fields, repo, candidate)


def up(store: Store, values: dict[str, object], proof: Session | None, *,
       prepared: PreparedUp | None = None) -> dict[str, object]:
    """Start a new window or reuse a selected window on the channel's bound repository."""
    if prepared is None:
        prepared = prepare_up(values)
    fields = prepared.fields
    channel = fields.optional("channel")
    if channel is None and proof is not None:
        channels = store.authenticate(proof).channels
        if len(channels) != 1:
            raise InvalidInput()
        channel = channels[0]
    binding = store_repo.up(store, fields.optional("name"), fields.optional("kind"), channel or "general",
                            prepared.repository, fields.optional("branch"), proof, prepared.candidate, tool=fields.optional("tool"),
                            naming=JoinName("lead", fields.optional("role"), fields.optional("focus")))
    session = binding.session or proof
    if session is None:
        raise InvalidInput()
    result: dict[str, object] = {
        "name": session.name, "handle": session.handle, "channel": binding.channel,
        "branch": binding.branch, "room_id": binding.room_id, "lead": binding.lead,
    }
    if binding.session is not None:
        result["secret"] = binding.session.secret
    return result


def join(store: Store, values: dict[str, object], proof: Session | None, *, observed: float | None = None) -> dict[str, object]:
    """Create, resume or parent a window on the Unix listener."""
    if "recover" in values and "resume" not in values:
        raise InvalidInput()
    resuming = "resume" in values
    actor = values.get("name") if resuming else (proof.name if proof is not None else "")
    op_key, values = _op_key(values, actor if isinstance(actor, str) else "", "resume" if resuming else "join", "", proof=proof)
    recover, values = _flag(values, "recover")
    helper = values.get("helper", False)
    if not isinstance(helper, bool):
        raise InvalidInput()
    fields = _Fields({key: value for key, value in values.items() if key != "helper"},
                     required=("kind",),
                     optional=("name", "channels", "resume", "cwd", "team", "repo", "git_dir", "tool", "role", "focus",
                               "codex_thread", "opencode_chat"),
                     arrays=("channels",))
    kind, name = fields.text("kind"), fields.optional("name")
    if name is not None and "resume" in values:
        name = canonical_name(name)
    kind = canonical_kind(kind)
    codex_thread, opencode_chat = fields.optional("codex_thread"), fields.optional("opencode_chat")
    if "resume" in values:
        if (proof is None or (name, fields.text("resume")) != (proof.name, proof.handle)
                or values.keys() - {"codex_thread", "opencode_chat"} != {"name", "kind", "resume", "cwd"}
                or fields.optional("cwd") is None):
            raise InvalidInput()
        if op_key is not None and opencode_chat is not None:
            op_key.allowed = lambda db: store_chat_owner.require(db, proof.name, kind, opencode_chat)
        with arm_op_key(op_key):
            session = store.resume_join(proof, kind, cwd=fields.text("cwd"), codex_thread=codex_thread,
                                        opencode_chat=opencode_chat, recover=recover, observed=observed)
    else:
        if (proof is not None) != helper or "cwd" in values or (helper and "codex_thread" in values):
            raise InvalidInput()
        repo = _repository(fields)
        policy = JoinName("helper" if helper else "builder", fields.optional("role"), fields.optional("focus"))
        tool = fields.optional("tool")
        with arm_op_key(op_key):
            session = store.join_named(policy, name, kind, tool=tool, parent=proof, repository=repo,
                                       channels=fields.array("channels") if "channels" in values else None,
                                       team=fields.optional("team"), codex_thread=codex_thread, opencode_chat=opencode_chat)
    return asdict(session)


def dispatch(
    store: Store, agent: Agent, method: str, path: str, values: dict[str, object], *, proof: Session | None = None,
    presence: Callable[[], PresenceActivity] | None = None, attachments: Sequence[Prepared] = (),
) -> dict[str, object]:
    """Validate and run an authenticated API request, then return its JSON fields."""
    actor = agent.name
    if path.startswith("/slots/"):
        return _slots(store, actor, method, path, values, proof)
    if path.startswith("/docs/"):
        return _document(store, actor, method, path.removeprefix("/docs/"), values)
    match (method, *path.split("/")[1:]):
        case ("POST", "events", request, "pickup"):
            from . import api_pickup

            return api_pickup.pickup(store, actor, request, values)
        case ("GET", "events", event_id):
            _Fields(values)
            row = asdict(store.show_event(actor, event_id))
            attach_event_metadata(store, actor, [row])
            return row
        case ("GET", "pending"):
            from .api_pickup import wait_payload

            _Fields(values)
            return wait_payload(store, actor, store.pending_actions(actor), actions=True)
        case ("GET", "inbox"):
            from .api_pickup import wait_payload

            fields = _Fields(values, optional=("after", "limit"))
            raw_limit = fields.optional("limit")
            if raw_limit is not None and not (raw_limit.isascii() and raw_limit.isdecimal() and len(raw_limit) <= 6):
                raise InvalidInput()
            entries, next_after = store.inbox_page(actor, after=fields.optional("after"), limit=20 if raw_limit is None else int(raw_limit))
            return {**wait_payload(store, actor, entries), "next_after": next_after}
        case ("GET", "whoami"):
            _Fields(values)
            return asdict(agent)
        case ("GET", "tasks"):
            fields = _Fields(values, optional=("channel", "all", "unrouted", "before"))
            if "unrouted" in values:
                if fields.text("unrouted") != "1" or "channel" not in values or "all" in values:
                    raise InvalidInput()
                return {"tasks": [asdict(t) for t in store.unrouted_tasks(
                    actor, fields.text("channel"), before=fields.optional("before"))]}
            if "before" in values:
                raise InvalidInput()
            if "all" in values and fields.text("all") != "1":
                raise InvalidInput()
            return {"tasks": [asdict(task) for task in store.task_overview(
                actor, channel=fields.optional("channel"), include_done="all" in values,
            )]}
        case ("GET", "tasks", task, "handoff"):
            fields = _Fields(values, optional=("claim_id",))
            return asdict(store.handoff(actor, task, claim_id=fields.optional("claim_id")))
        case ("GET", "tasks", task, "thread"):
            fields = _Fields(values, optional=("limit", "before", "claim_id"))
            try:
                limit = int(fields.text("limit")) if "limit" in values else 20
            except ValueError as error:
                raise InvalidInput() from error
            rows = [asdict(event) for event in store.read_thread(
                actor, task, limit=limit, before=fields.optional("before"), claim_id=fields.optional("claim_id"),
            )]
            attach_event_metadata(store, actor, rows)
            return {"events": rows}
        case ("POST", "team", "create"):
            fields = _Fields(values, required=("channel", "team"))
            store.team_create(actor, fields.text("channel"), fields.text("team"))
            return {"channel": fields.text("channel"), "team": fields.text("team")}
        case ("POST", "coordinator" | "lead" | "team" as role, "take"):
            replace = values.get("replace", False)
            if not isinstance(replace, bool):
                raise InvalidInput()
            fields = _Fields({key: value for key, value in values.items() if key != "replace"},
                             required=("channel", "team") if role == "team" else ("channel",), optional=("expect",))
            channel = fields.text("channel")
            expect = fields.optional("expect")
            if role == "team":
                team = fields.text("team")
                slot = store.team_take(actor, channel, team, replace=replace, expect=expect)
                return {"channel": channel, "team": team, **asdict(slot)}
            slot = store.lead_take(actor, channel, replace=replace, expect=expect)
            return {"channel": channel, "coordinator": actor, **asdict(slot)}
        case ("POST", "tasks"):
            fields = _Fields(values, required=("channel", "brief"),
                             optional=("builder", "reviewer", "owned_files", "team", "group", "brief_path", "initial_state"),
                             arrays=("owned_files",))
            initial_state = fields.optional("initial_state")
            return asdict(store.create_task(
                actor, fields.text("channel"), fields.text("brief"), builder=fields.optional("builder"),
                reviewer=fields.optional("reviewer"), owned_files=fields.array("owned_files"),
                team=fields.optional("team"), group=fields.optional("group"), brief_path=fields.optional("brief_path"),
                initial_state="ready" if initial_state is None else initial_state,
            ))
        case ("GET", "tasks", "next"):
            fields = _Fields(values, optional=("channel",))
            return {"tasks": [asdict(task) for task in store.task_next(actor, channel=fields.optional("channel"))]}
        case ("POST", "tasks", task, "move"):
            restart, values = _flag(values, "restart")
            fields = _Fields(values, required=("team", "cause", "expected_state"),
                             optional=("builder", "reviewer", "expected_claim", "expected_team", "expected_move"))
            expected = MoveSnapshot(fields.text("expected_state"), fields.optional("expected_claim"),
                                    fields.optional("expected_team"), fields.optional("expected_move"))
            return asdict(store.task_move(actor, task, team=fields.text("team"), cause=fields.text("cause"),
                                          builder=fields.optional("builder"), reviewer=fields.optional("reviewer"),
                                          expected=expected, proof=proof, restart=restart))
        case ("POST", "tasks", task, "assign"):
            restart, values = _flag(values, "restart")
            release, values = _flag(values, "release_coordinator")
            fields = _Fields(values, optional=("builder", "reviewer", "team", "claim_id", "cause",
                                               "expected_state", "expected_claim"))
            event = store.task_assign(actor, task, builder=fields.optional("builder"),
                                      reviewer=fields.optional("reviewer"), team=fields.optional("team"),
                                      claim_id=fields.optional("claim_id"), cause=fields.optional("cause"),
                                      restart=restart, expected_state=fields.optional("expected_state"),
                                      expected_claim=fields.optional("expected_claim"), release_coordinator=release)
            moved = store_roles.membership_changes(store, event.id)
            return {**asdict(event), **({"membership": moved} if moved else {})}
        case _:
            return _workflow(store, actor, method, path, values, proof=proof, presence=presence, attachments=attachments)


def _post_result(event: Event) -> dict[str, object]:
    result = asdict(event)
    if unmatched := event.data.get("unmatched_mentions"):
        result["unmatched_mentions"] = unmatched
    return result


def _flag(values: dict[str, object], name: str) -> tuple[bool, dict[str, object]]:
    value = values.get(name, False)
    if not isinstance(value, bool):
        raise InvalidInput()
    return value, {k: v for k, v in values.items() if k != name}


def _workflow(store: Store, actor: str, method: str, path: str, values: dict[str, object], *,
              proof: Session | None = None, presence: Callable[[], PresenceActivity] | None = None,
              attachments: Sequence[Prepared] = ()) -> dict[str, object]:
    match (method, *path.split("/")[1:]):
        case ("POST", "claim"):
            generated, values = _flag(values, "generated")
            fields = _Fields(values, required=("worktree",), optional=("task_id", "ready_channel", "cause"))
            return asdict(store.claim(actor, fields.optional("task_id"), worktree=fields.text("worktree"),
                                      ready_channel=fields.optional("ready_channel"), cause=fields.optional("cause"), public=True, generated=generated, proof=proof))
        case ("POST", "tasks", task, "claim", "check" | "status" as action):
            fields = _Fields(values, optional=("claim_id",))
            claim_id = fields.optional("claim_id")
            if action == "check" and claim_id is not None:
                return asdict(store.claim_check(actor, task, claim_id))
            return asdict(store.claim_status(actor, task, claim_id))
        case ("POST", "tasks", task, "renew"):
            fields = _Fields(values, required=("claim_id",))
            return asdict(store.renew(actor, task, fields.text("claim_id")))
        case ("POST", "tasks", task, "post"):
            op_key, values = _op_key(values, actor, "post", task)
            fields = _Fields(values, required=("text",), optional=("cause", "claim_id"))
            return _keyed(op_key, lambda: store.post(actor, task, fields.text("text"), cause=fields.optional("cause"),
                                                            claim_id=fields.optional("claim_id"), attachments=attachments), _post_result,
                          attachments=attachments)
        case ("POST", "tasks", task, "own"):
            fields = _Fields(values, required=("path", "claim_id", "cause"))
            return asdict(store_grants.own(store, actor, task, fields.text("claim_id"), fields.text("path"), cause=fields.text("cause")))
        case ("POST", "tasks", task, "grant"):
            fields = _Fields(values, required=("path", "cause"))
            return asdict(store_grants.grant(store, actor, task, fields.text("path"), cause=fields.text("cause")))
        case ("POST", "tasks", task, "review", "request"):
            fields = _Fields(values, required=("claim_id", "commit"), optional=("cause",))
            return asdict(store.review_request(actor, task, fields.text("claim_id"), fields.text("commit"),
                                               cause=fields.optional("cause")))
        case ("POST", "tasks", task, "review", "verdict"):
            fields = _Fields(values, required=("commit", "result", "text"), optional=("cause",))
            return asdict(store.verdict(actor, task, fields.text("commit"), fields.text("result"),
                                        fields.text("text"), cause=fields.optional("cause"), attachments=attachments))
        case ("POST", "tasks", task, "decision", "ask"):
            fields = _Fields(values, required=("question", "recommendation", "options", "cause"),
                             optional=("claim_id",), arrays=("options",))
            return asdict(store.decision_ask(
                actor, task, fields.text("question"), fields.text("recommendation"), fields.array("options"),
                cause=fields.text("cause"), claim_id=fields.optional("claim_id"),
            ))
        case ("POST", "decisions", decision, "answer"):
            fields = _Fields(values, required=("relayed",))
            return asdict(store.decision_answer(actor, decision, fields.text("relayed")))
        case ("POST", "tasks", task, "ask"):
            op_key, values = _op_key(values, actor, "ask", task)
            fields = _Fields(values, required=("target", "text"), optional=("cause",))
            return _keyed(op_key, lambda: store.ask(actor, task, fields.text("target"), fields.text("text"),
                                                           cause=fields.optional("cause"), attachments=attachments), asdict,
                          attachments=attachments)
        case ("POST", "questions", question, "answer"):
            fields = _Fields(values, required=("text",), optional=("cause",))
            return asdict(store.answer(actor, question, fields.text("text"), cause=fields.optional("cause"), attachments=attachments))
        case ("POST", "tasks", task, "reclaim"):
            fields = _Fields(values, required=("worktree", "from_claim"), optional=("cause", "opencode_chat"))
            if proof is None:
                raise InvalidInput()
            recovered, replacement = store.task_reclaim(
                actor, task, fields.text("worktree"), from_claim=fields.text("from_claim"),
                proof=proof, cause=fields.optional("cause"), opencode_chat=fields.optional("opencode_chat"),
            )
            return {"claim": asdict(recovered), "session": asdict(replacement)}
        case ("POST", "tasks", task, "takeover"):
            generated, values = _flag(values, "generated")
            fields = _Fields(values, required=("worktree",), optional=("cause", "from_claim", "base", "target_head"))
            return asdict(store.takeover(actor, task, fields.text("worktree"), cause=fields.optional("cause"),
                                         from_claim=fields.optional("from_claim"), base=fields.optional("base"),
                                         target_head=fields.optional("target_head"), public=True,
                                         generated=generated, proof=proof))
        case ("POST", "tasks", task, "state"):
            fields = _Fields(values, required=("state", "cause"))
            return asdict(store.task_set_state(actor, task, fields.text("state"), cause=fields.text("cause")))
        case ("POST", "tasks", task, "cancel"):
            fields = _Fields(values, required=("reason",), optional=("cause",))
            return asdict(store.task_cancel(actor, task, fields.text("reason"), cause=fields.optional("cause")))
        case ("POST", "tasks", task, "close"):
            fields = _Fields(values, required=("reason",))
            return asdict(store.close_unmerged(actor, task, fields.text("reason")))
        case ("POST", "tasks", task, "done"):
            fields = _Fields(values, required=("merged", "cause"))
            return asdict(store.mark_done(
                actor, task, merged=fields.text("merged"), cause=fields.text("cause"), proof=proof, presence=presence,
            ))
        case ("POST", "tasks", task, "pr"):
            fields = _Fields(values, required=("url", "head"))
            return asdict(store.record_pr(actor, task, url=fields.text("url"), head=fields.text("head")))
        case ("POST", "tasks", task, "merged"):
            fields = _Fields(values, required=("merge_sha",))
            if proof is None:
                raise InvalidInput()
            return asdict(store.mark_merged(actor, task, merge_sha=fields.text("merge_sha"), proof=proof))
        case ("POST", "tasks", task, "reviewer-pool"):
            fields = _Fields(values, required=("members",), arrays=("members",))
            return asdict(store_review.set_pool(store, actor, task, fields.array("members")))
        case ("POST", "tasks", task, "review", "accept"):
            fields = _Fields(values, required=("commit", "reason"))
            return asdict(store_review.accept(store, actor, task, fields.text("commit"), fields.text("reason")))
        case ("POST", "tasks", task, "review", "withdraw"):
            park, rest = _flag(values, "park")
            fields = _Fields(rest, required=("cause", "reason"))
            return asdict(store_review_withdraw.withdraw(store, actor, task, fields.text("cause"), fields.text("reason"), park=park))
        case ("POST", "ack"):
            if values.get("all") is True:
                filters = {k: v for k, v in values.items() if k != "all"}
                if filters.keys() - {"type", "task"} or not all(_is_text(v) for v in filters.values()):
                    raise InvalidInput()
                fields = _Fields(filters, optional=("type", "task"))
                return {"acked": store.ack_all(actor, event_types=inbox_types(fields.optional("type")), task_id=fields.optional("task"))}
            fields = _Fields(values, required=("event_ids",), arrays=("event_ids",))
            report = store.ack_report(actor, fields.array("event_ids"))
            extra = {"skipped": report.absent, "helper_open": report.helper_open}
            return {"acked": report.acked, **{key: value for key, value in extra.items() if value}}
        case _:
            raise NotFound()


def _number(value: str) -> int:
    if not (0 < len(value) <= 19 and value.isascii() and value.isdecimal() and 0 < int(value) < 2**63):
        raise InvalidInput()
    return int(value)


def _document(store: Store, actor: str, method: str, action: str, values: dict[str, object]) -> dict[str, object]:
    from . import store_docs as docs

    provenance = ("cause", "path", "commit_sha")

    def fields(*required: str, optional: tuple[str, ...] = ()) -> _Fields:
        return _Fields(values, required=required, optional=optional)

    match method, action:
        case "POST", "create":
            f = fields("board", "title", "reason", optional=("space", "body", *provenance))
            return asdict(
                docs.create(
                    store,
                    actor,
                    f.text("board"),
                    f.text("title"),
                    f.optional("body"),
                    f.text("reason"),
                    space=f.optional("space"),
                    **{k: f.optional(k) for k in provenance},
                )
            )
        case "POST", "update":
            f = fields("doc_id", "base", "reason", optional=("body", *provenance))
            return asdict(
                docs.update(
                    store,
                    actor,
                    f.text("doc_id"),
                    f.optional("body"),
                    _number(f.text("base")),
                    f.text("reason"),
                    **{k: f.optional(k) for k in provenance},
                )
            )
        case "POST", "restore":
            f = fields("doc_id", "version", "base")
            return asdict(
                docs.restore(store, actor, f.text("doc_id"), _number(f.text("version")), _number(f.text("base")))
            )
        case "POST", "comment":
            f = fields("doc_id", "text", optional=("at", "reply"))
            return asdict(
                docs.comment(
                    store, actor, f.text("doc_id"), f.text("text"), at=f.optional("at"), reply=f.optional("reply")
                )
            )
        case "POST", "resolve":
            return asdict(docs.resolve(store, actor, fields("comment_id").text("comment_id")))
        case "POST", "review/request":
            f = fields("doc_id", "version", "reviewer")
            return asdict(
                docs.request_review(store, actor, f.text("doc_id"), _number(f.text("version")), f.text("reviewer"))
            )
        case "POST", "review/verdict":
            f = fields("doc_id", "version", "result", "text")
            return asdict(
                docs.verdict(
                    store, actor, f.text("doc_id"), _number(f.text("version")), f.text("result"), f.text("text")
                )
            )
        case "GET", "read":
            f = fields("doc_id", optional=("version",))
            version = f.optional("version")
            return asdict(
                docs.read(
                    store, actor, f.text("doc_id"), version=_number(version) if version is not None else None
                )
            )
        case "GET", "diff":
            f = fields("doc_id", "from_version", "to_version")
            return {
                "diff": docs.diff(
                    store, actor, f.text("doc_id"), _number(f.text("from_version")), _number(f.text("to_version"))
                )
            }
        case "GET", "versions":
            f = fields("doc_id", optional=("before", "limit"))
            before = f.optional("before")
            return {
                "versions": [
                    asdict(v)
                    for v in docs.versions(
                        store,
                        actor,
                        f.text("doc_id"),
                        before=_number(before) if before is not None else None,
                        limit=_number(f.optional("limit") or "50"),
                    )
                ]
            }
        case "GET", "list":
            f = fields(optional=("board", "status", "before", "limit"))
            return {
                "docs": [
                    asdict(v)
                    for v in docs.list_docs(
                        store,
                        actor,
                        board=f.optional("board"),
                        status=f.optional("status"),
                        before=f.optional("before"),
                        limit=_number(f.optional("limit") or "50"),
                    )
                ]
            }
        case "GET", "comments":
            f = fields("doc_id", optional=("parent", "after", "limit"))
            parent = f.optional("parent")
            return {
                "comments": [
                    asdict(v)
                    for v in docs.comments(
                        store,
                        actor,
                        f.text("doc_id"),
                        parent=parent,
                        after=f.optional("after"),
                        limit=_number(f.optional("limit") or ("20" if parent else "50")),
                    )
                ]
            }
    raise NotFound()


def wait_options(values: dict[str, object]) -> tuple[str, float]:
    """Validate the classified wait body before replacing any live waiter."""
    _, values = _flag(values, "show_once")
    mode, timeout = values.get("mode"), values.get("timeout", 30)
    if values.keys() - {"mode", "timeout"} or not isinstance(mode, str) or mode not in {"all", "needs_me", "directed"}:
        raise InvalidInput()
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 <= timeout < float("inf"):
        raise InvalidInput()
    return mode, float(min(timeout, 30))


def _slots(store: Store, actor: str, method: str, path: str, values: dict[str, object], proof: Session | None) -> dict[str, object]:
    from . import store_slots

    if (method, path) == ("GET", "/slots/who"):
        fields = _Fields(values, optional=("limit", "after"))
        limit = _number(fields.text("limit")) if "limit" in values else MAX_PAGE_SIZE
        after = _number(fields.text("after")) if "after" in values else 0
        return asdict(store_slots.who(store, actor, limit=limit, after=after))
    if method != "POST":
        raise NotFound()
    args = values.copy()
    grant: store_slots.Ticket | None
    if path == "/slots/take":
        ttl = args.pop("ttl", store_slots.DEFAULT_TTL)
        wait = args.pop("wait", store_slots.DEFAULT_WAIT)
        fields = _Fields(args, required=("name",), optional=("attempt",))
        if type(ttl) is not int or type(wait) is not int:
            raise InvalidInput()
        grant = store_slots.take(store, actor, fields.text("name"), ttl=ttl, wait=wait, attempt=fields.optional("attempt"))
    elif path in ("/slots/poll", "/slots/renew"):
        ticket = args.pop("ticket", None)
        fields = _Fields(args, required=("name",), optional=("attempt",))
        if type(ticket) is not int:
            raise InvalidInput()
        if path == "/slots/renew":
            grant = store_slots.renew(store, actor, fields.text("name"), ticket, attempt=fields.optional("attempt"), proof=proof)
        else:
            grant = store_slots.poll(store, actor, fields.text("name"), ticket, attempt=fields.optional("attempt"))
    elif path == "/slots/withdraw":
        fields = _Fields(args, required=("name", "attempt"))
        store_slots.withdraw(store, actor, fields.text("name"), attempt=fields.text("attempt"))
        return {"status": "withdrawn"}
    elif path == "/slots/release":
        fields = _Fields(args, required=("name",))
        store_slots.release(store, actor, fields.text("name"))
        return {"name": fields.text("name"), "status": "released"}
    else:
        raise NotFound()
    return asdict(grant) if grant else {"status": "timeout"}
