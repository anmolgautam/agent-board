import pytest

from agent_board.path_policy import forbidden_path_part


@pytest.mark.parametrize("part", ["", ".", "..", ".git", ".GiT", ".env", ".EnV", ".env.", ".ENV.local"])
def test_refuses_private_and_unsafe_parts(part: str) -> None:
    assert forbidden_path_part(part)


@pytest.mark.parametrize("part", ["docs", "guide.md", ".gitignore", ".environment", "example.env"])
def test_allows_ordinary_parts(part: str) -> None:
    assert not forbidden_path_part(part)
