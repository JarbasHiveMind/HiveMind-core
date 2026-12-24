"""A nested server must not install a client that sends for another client."""
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement

# with these, an answer of type hive.send.upstream makes the nested server send
UNSAFE = ["1.3.2a2", "1.3.18a1"]


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="HiveMind-core#509")
def test_no_client_release_that_sends_for_an_answer_is_accepted():
    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    project = tomllib.loads(pyproject.read_text())["project"]
    client = next(r for r in map(Requirement, project["dependencies"])
                  if r.name == "hivemind_bus_client")
    assert list(client.specifier.filter(UNSAFE, prereleases=True)) == []
