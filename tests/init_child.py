"""Run `board` for a setup test as a program of its own, and end it loudly when it reaches for the real home."""

import os
from pathlib import Path
import pwd
import sys
from types import SimpleNamespace

_REAL_HOME = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
_CODE = tuple(os.path.realpath(path) for path in (*sys.path, sys.prefix, sys.base_prefix, Path(__file__).parents[1]) if path)
_WRITES = {"os.mkdir": 1, "os.rename": 2, "os.symlink": 2, "os.link": 2, "os.remove": 1, "os.rmdir": 1, "os.chmod": 1, "os.truncate": 1}


def _below(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _guard(event: str, args: tuple[object, ...]) -> None:
    if event == "open":
        paths, writes = args[:1], bool(isinstance(args[2], int) and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
    elif event in _WRITES:
        paths, writes = args[:_WRITES[event]], True
    else:
        return
    for path in paths:
        if not isinstance(path, (str, bytes)):
            continue
        real = os.path.realpath(os.fsdecode(path))
        if _below(real, _REAL_HOME) and (writes or not any(_below(real, folder) for folder in _CODE)):
            os.write(2, f"\nTOUCHED THE REAL HOME: {event}\n".encode())
            os._exit(97)


def _interrupt_after(call: str, ending: str) -> None:
    """Press Ctrl-C right after the first ``call`` of os that put a file with this ending in place."""
    if call == "attached":
        from agent_board import install_attach

        def stop(_repository: object) -> bool:
            raise KeyboardInterrupt

        install_attach.exclude_board = stop
        return
    real = getattr(os, call)

    def interrupted(source: object, target: object, *args: object, **kwargs: object) -> None:
        real(source, target, *args, **kwargs)
        if os.fsdecode(target).endswith(ending):
            setattr(os, call, real)
            raise KeyboardInterrupt

    setattr(os, call, interrupted)


def main() -> int:
    if _below(os.path.realpath(Path.home()), _REAL_HOME):
        os.write(2, b"\nTOUCHED THE REAL HOME: HOME is not a test folder\n")
        return 97
    sys.addaudithook(_guard)
    from agent_board import cli, cli_lifecycle, cli_owner, release

    skill = Path(os.environ["TEST_SKILL"])
    release._SYSTEM_APPS = Path(os.environ["TEST_APPS"])
    release.packaged_skill = lambda: skill
    # No test starts a server of its own or opens the browser of this computer.
    cli_lifecycle._spawn = lambda *_args: os._exit(98)
    cli_owner.subprocess = SimpleNamespace(run=lambda *_args, **_kwargs: None, DEVNULL=None, SubprocessError=OSError)
    if build := os.environ.get("TEST_BUILD"):
        from agent_board import client, install_look

        client.build_id = install_look.build_id = lambda: build
    if touch := os.environ.get("TEST_TOUCH"):
        Path(touch).open("a").close()
    if interrupt := os.environ.get("TEST_INTERRUPT"):
        _interrupt_after(*interrupt.split(":", 1))
    return cli.main()


if __name__ == "__main__":
    sys.exit(main())
