"""Export the web API schema offline with `python -m agent_board.web_api.generate`."""

import argparse
import json
from pathlib import Path


def openapi_bytes() -> bytes:
    """Return the deterministic OpenAPI representation of the REST contract."""
    from . import create_api_app

    return (json.dumps(create_api_app().openapi(), indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def main() -> None:
    """Write the schema to the supplied path."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_bytes(openapi_bytes())


if __name__ == "__main__":
    main()
