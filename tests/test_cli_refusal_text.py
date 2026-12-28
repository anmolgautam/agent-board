"""A refused command says what is wrong and shows that command's usage, without repeating what was typed."""

from __future__ import annotations

import pytest

from agent_board.cli_parser import parser, validate


SECRET = "typed-by-the-user"

REFUSALS = [
    (["task", "claim", SECRET, "--new-worktree"], "task claim", "--new-worktree needs a task id and --cause e-N."),
    (["takeover", SECRET, "--new-worktree"], "takeover", "--new-worktree needs a task id and --cause e-N."),
    (["task", "assign", SECRET], "task assign", "Name --builder, --team or --reviewer."),
    (["task", "assign", "T1", "--reviewer", f"{SECRET},b", "--builder", SECRET], "task assign",
     "A reviewer list is set on its own. Change the builder or team in a second command."),
    (["ack"], "ack", "Give event ids or --all, not both."),
    (["ack", SECRET, "--task", SECRET], "ack", "--type and --task work only with --all."),
    (["wait", "--task", SECRET], "wait", "--type and --task work only with --for-me."),
    (["wait", "--after", "1"], "wait", "--after, --page-size and --retry-delay work only with --follow."),
    (["wait", "--follow", "--timeout", "0"], "wait", "With --follow, --timeout must be above 0 and --after 0 or higher."),
    (["wait", "--follow", "--page-size", "51"], "wait", "--page-size takes 1 to 50."),
    (["wait", "--follow", "--retry-delay", "31"], "wait", "--retry-delay takes 0.1 to 30 seconds."),
    (["listen", "--timeout", SECRET], "listen", "--timeout takes seconds or minutes, for example 45s or 10m."),
    (["listen", "--timeout", "61m"], "listen", "--timeout is at most 60m."),
    (["run", "--max-seconds", "0", "T1", "--", SECRET], "run", "--max-seconds takes more than 0 and at most 14400."),
    (["run", "T1"], "run", "Add the command to run after --."),
    (["slot", "run", SECRET], "slot run", "Add the command to run after --."),
    (["join", "--helper"], "join", "A helper, or --resume with a handle, also needs --kind."),
    (["join", "--resume", "--kind", "claude"], "join", "--resume without a handle needs your agent name."),
    (["serve", "--port", "70000"], "serve", "--port takes 0 to 65535."),
    (["doc", "create", "--board", "b", "--title", "t", "--reason", SECRET, "--repo-file", SECRET], "doc create",
     "--repo-file and --commit go together."),
]


@pytest.mark.parametrize("argv,command,message", REFUSALS, ids=[" ".join(case[0][:3]) for case in REFUSALS])
def test_the_refusal_names_the_problem_and_the_command(argv, command, message, capsys):
    root = parser()
    with pytest.raises(SystemExit) as error:
        validate(root, root.parse_args(argv))
    assert error.value.code == 2
    usage, _, rest = capsys.readouterr().err.partition(f"\n{message}\n")
    assert usage.startswith(f"usage: board {command} ")
    assert rest == ""
    assert SECRET not in usage


@pytest.mark.parametrize("argv", [["handoff"], ["task", "claim", "T1", SECRET]])
def test_a_parser_refusal_still_does_not_repeat_what_was_typed(argv, capsys):
    with pytest.raises(SystemExit):
        parser().parse_args(argv)
    assert SECRET not in capsys.readouterr().err
