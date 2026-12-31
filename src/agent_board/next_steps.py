"""What a person can do next, in words. Only the words about an OpenCode chat have their own place, `cli_opencode.waits`.

The page, the Agents page and `board status` show them as they are, so each one names a step that a person can take,
and none says more than the board knows.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .agent_kinds import kind_label
from .cli_opencode import not_confirmed, waits

if TYPE_CHECKING:
    from .health_read import WakeView, Work

_CHECK = "Check the board."
_LISTEN = "Check the board and keep listening."
_ASKS = "If the board then shows a wake request, approve it."
_NO_CHAT = "Its chat no longer exists."
_LABELS = {"claude": "Claude", "codex": "Codex", "opencode": "OpenCode"}
_UNNAMED = kind_label("other", None)
# These come first: an archived chat takes no line before it is restored, and a line must not decide about an open revert.
_BEFORE_THE_LINE = frozenset(code for reason in ("revert", "opencode_archived", "interrupted_asks") for code in (reason, not_confirmed(reason)))


@dataclass(frozen=True, slots=True)
class CodexOff:
    """Why Codex cannot be woken: what is wrong, what the owner does about it, and what an agent asks its owner to do."""

    wrong: str
    todo: str
    ask: str

    @property
    def for_owner(self) -> str:
        """The words where something beside them says that Codex wake is off."""
        return f"{self.wrong} {self.todo}"

    @property
    def for_agent(self) -> str:
        """The same for an agent, which cannot change the program or restart the board."""
        return f"{self.wrong} {self.ask}"


def _refused(wrong: str, owner: str, agent: str) -> CodexOff:
    """Only a start of the board checks a refused program again. The path file and the program are read anew then."""
    return CodexOff(wrong, f"{owner}, then run board down and board up.",
                    f"Ask your owner to {agent}, and then to run board down and board up.")


CODEX_OFF = {
    "codex_not_set_up": CodexOff(
        "Codex wake is not set up on this computer.", "The guide says how, under Wake a Codex window.",
        "Ask your owner to set it up; the guide says how, under Wake a Codex window.",
    ),
    "codex_not_allowed": _refused(
        "The program named in codex-path is missing, or other users of this computer can change it, its folder or codex-path.",
        "Repair that", "repair that",
    ),
    "codex_too_old": _refused("Codex is too old for wake: it needs Codex CLI 0.171.0 or later.", "Update Codex", "update Codex"),
    "codex_no_version": _refused("The Codex program did not say its version.", "Repair or reinstall it", "repair or reinstall it"),
    "codex_no_answer": CodexOff("Codex did not answer in time.", "The board checks again by itself.", "The board checks again by itself."),
}


@dataclass(frozen=True, slots=True)
class Fix:
    """One step for a person: what to say first, the text to paste or to run, and what to do after it."""

    say: str
    text: str | None = None
    kind: Literal["paste", "run"] | None = None
    then: str | None = None


@dataclass(frozen=True, slots=True)
class Chat:
    """An agent and the app its chat runs in."""

    agent: str
    app: str

    @property
    def named(self) -> str:
        """The chat with the name of its app, when the board knows that name."""
        return "chat" if self.app == _UNNAMED else f"{self.app} chat"

    @property
    def place(self) -> str:
        """Where the person looks for the chat."""
        return "there" if self.app == _UNNAMED else f"in {self.app}"


@dataclass(frozen=True, slots=True)
class Lead:
    """Who leads the project, and what the board knows about reaching them."""

    chat: Chat | None
    reached: bool = True
    chat_gone: bool = False
    # The control project refuses a new lead while this one has a session, and a chat that is gone still has one.
    replaceable: bool = True
    # Why the board cannot start this chat now, as a code of `why_not_now`.
    cause: str | None = None


@dataclass(frozen=True, slots=True)
class Case:
    """One agent that owes work and shows no sign of life."""

    chat: Chat
    project: str
    work: "Work"
    subject: str
    wakeable: bool
    waits_for_approval: bool
    chat_gone: bool
    silent_for_a_day: bool
    parent: Chat | None
    lead: Lead
    # Why the board cannot start the chat that gets the line, which is the parent's for a helper.
    cause: str | None = None


def codex_wake_off(reason: object) -> str | None:
    """Tell the owner that Codex wake is off, why and what to do, or nothing for a reason this version does not know."""
    off = CODEX_OFF.get(reason) if isinstance(reason, str) else None
    if off is None:
        return None
    return off.for_owner if reason == "codex_not_set_up" else f"Codex wake is off. {off.for_owner}"


def why_not_now(cause: str | None) -> str | None:
    """Say what keeps the board from starting a chat now, and whether that ends by itself or somebody must act."""
    return waits(cause) or codex_wake_off(cause)


def app_label(kind: str, tool: str | None) -> str:
    """Name the app of an agent the way its maker writes it."""
    label = _LABELS.get(kind) or kind_label(kind, tool)
    return label[0].upper() + label[1:]


def _paste(say: str, text: str, then: str | None = None) -> Fix:
    return Fix(say, text, "paste", then)


def _open(chat: Chat) -> str:
    return f"Open its {chat.named}"


def _open_named(chat: Chat) -> str:
    return f"Open the {chat.named} of {chat.agent}"


def _paste_there(where: str, text: str, cause: str | None = None, then: str | None = None) -> Fix:
    """Paste into a chat that the board cannot start, and say why it cannot. The pasted line needs no wake."""
    why = why_not_now(cause)
    if why is not None and cause in _BEFORE_THE_LINE:
        # The board has looked at this chat, so there is no second way for one that is gone.
        return _paste(f"{where}. {why} Then paste:", text)
    return _paste(f"{where} and paste:", text, " ".join(part for part in (why, then) if part) or None)


def _hand_over(work: "Work", subject: str) -> str:
    thing = {"review": f"the review of {subject}", "doc_review": f"the review of {subject}",
             "question": f"the open question in {subject}"}.get(work, subject)
    return f"Give {thing} to another agent."


def _not_done(work: "Work", subject: str) -> str:
    if work == "question":
        return f"has not answered the question in {subject}"
    return f"has not finished {f'the review of {subject}' if work in ('review', 'doc_review') else subject}"


def approve(agent: str, *, work_waits: bool = False) -> Fix:
    """Approve an open wake request. Only the owner's own terminal can do that."""
    return Fix(
        "Approve its wake request. Run this in your own terminal:", f"board wake approve {agent}", "run",
        "After that the board starts it for the work that waits." if work_waits else None,
    )


def reach(case: Case) -> Fix:
    """Say how to get work going that waits for an agent without a sign of life."""
    if case.waits_for_approval:
        return approve(case.chat.agent, work_waits=True)
    if case.chat_gone:
        return _without_chat(case)
    chat = case.chat
    if case.parent is not None:
        chat = case.parent
        say = f"{chat.agent} runs this helper. {_open_named(chat)}"
        text = f"{_CHECK} Your helper {case.chat.agent} {_not_done(case.work, case.subject)}."
        return _paste_there(say, text, case.cause, _second_way(case, chat))
    return _paste_there(_open(chat), _CHECK if case.wakeable else _LISTEN, case.cause, _second_way(case, chat))


def _second_way(case: Case, chat: Chat) -> str | None:
    """After a day of silence the chat may be gone. The board does not know, so this is an "if"."""
    if not case.silent_for_a_day:
        return None
    again = f"If that chat is still {chat.place}, open it again."
    lead = case.lead.chat
    if lead is None or lead.agent in (chat.agent, case.chat.agent):
        return again
    return f"{again} If it is gone, tell {lead.agent}: {_hand_over(case.work, case.subject)}"


def _without_chat(case: Case) -> Fix:
    lead, text = case.lead, _hand_over(case.work, case.subject)
    skill = "Use the agent-board skill"
    if lead.chat is None:
        return _paste(
            f"{_NO_CHAT} Nobody leads this project. Open a new chat in its folder and paste:",
            f"{skill}, join channel {case.project} and take its lead. Then check the board.",
        )
    if lead.chat.agent == case.chat.agent or lead.chat_gone:
        name = lead.chat.agent
        if not lead.replaceable:
            return Fix(
                f"The chat of {name} no longer exists. This project cannot get another lead in this version. "
                f'If you have the name and handle of {name}, follow "Continue on the next day" in the guide.'
            )
        return _paste(
            f"The chat of {name} no longer exists. Open a new chat in this project's folder and paste:",
            f"{skill} and join channel {case.project}. I approve that you replace {name} as its lead. Then check the board.",
        )
    if lead.reached:
        return _paste(f"{_NO_CHAT} Paste to {lead.chat.agent}, who leads this project:", text)
    return _paste_there(
        f"{_NO_CHAT} {lead.chat.agent} leads this project and cannot be reached either. {_open_named(lead.chat)}",
        f"Check the board, then {text[0].lower()}{text[1:]}", lead.cause,
    )


def _claude_setup(chat: Chat) -> Fix:
    return _paste_there(
        _open(chat), "Run board wake channel-setup with your own selector and show me what it prints.", None,
        "Close that chat. Start Claude in your terminal with the first line it printed. Paste the second line into the new "
        "chat. Then approve the wake request that the board shows.",
    )


def ended_wake(chat: Chat, kind: str) -> Fix:
    """Turn on a wake that has run out."""
    return _claude_setup(chat) if kind == "claude" else _paste_there(_open(chat), "Turn wake on again.", None, _ASKS)


def ending_wake(chat: Chat, cause: str | None = None) -> Fix:
    """Keep a wake that still works: any call of this chat gives it seven new days."""
    return _paste_there(_open(chat), _CHECK, cause)


def reachable_again(chat: Chat, kind: str, wake: "WakeView") -> Fix | None:
    """Say how an agent without waiting work can receive work again, or None when its wake works.

    Only the Agents page shows this, beside a few words that name the reason. So this repeats no reason.
    """
    if wake.chat_gone:
        return Fix(_NO_CHAT)
    if wake.works:
        return None
    match wake.state, wake.reason:
        case "verified", _:
            return held_back(chat)
        case "pending", _:
            return approve(chat.agent)
        case "approved", _:
            return _paste_there(_open(chat), _CHECK)
        case "expired", _:
            return ended_wake(chat, kind)
        case _, "unsupported_tool" | "other_project":
            return _paste_there(_open(chat), _LISTEN)
        case _, "terminal_channel_required":
            return _paste_there(_open(chat), _LISTEN, None, "The board can only start Claude in a terminal.")
        case _, "channel_disconnected":
            return Fix("In its Claude chat, open /mcp and reconnect agent-board.")
        case _, "codex_unavailable":
            off = CODEX_OFF.get(wake.cause or "")
            return Fix("The guide names the settings under Wake a Codex window." if off is None else off.for_owner)
        case _, "wake_on_hold":
            return _paste_there(_open(chat), _CHECK, wake.cause)
        case _:
            return _claude_setup(chat) if kind == "claude" else _paste_there(_open(chat), "Turn wake on.", None, _ASKS)


def held_back(chat: Chat) -> Fix:
    """Go on at once although a wake limit holds the waiting work back. A line in the chat needs no wake."""
    return _paste_there(_open(chat), _CHECK)


def reach_parent(parent: Chat, cause: str | None = None) -> Fix:
    """A helper gets its work through the agent that started it."""
    return _paste_there(f"{parent.agent} runs this helper. {_open_named(parent)}", _CHECK, cause)
