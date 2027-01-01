import datetime
import platform
import shutil
from pathlib import Path

import pytest

from tests.integration import cloud
from tests.integration.harness import Pi

LAST_RUN = Path(__file__).resolve().parent / "last-run"  # in .gitignore


def pytest_configure(config):
    if not hasattr(config, "workerinput"):  # once, not in every worker
        shutil.rmtree(LAST_RUN, ignore_errors=True)


def pytest_collection_modifyitems(items):
    if platform.machine().startswith("armv6"):
        for item in items:
            if Path(__file__).parent in item.path.parents:
                item.add_marker(pytest.mark.skip(reason="not on the real Pi"))


@pytest.fixture(scope="session")
def certificates(tmp_path_factory):
    return cloud.make_certificates(tmp_path_factory.mktemp("certificates"))


@pytest.fixture
def make_pi(tmp_path, certificates, request):
    made = []

    def make(at="2027-03-01 12:00", **env):
        pi = Pi(tmp_path, certificates, datetime.datetime.fromisoformat(at), **env)
        made.append(pi)
        return pi
    yield make
    for pi in made:
        pi.close()
        keep = LAST_RUN / request.node.name.replace("/", "_")
        keep.mkdir(parents=True, exist_ok=True)
        (keep / "timeline.txt").write_text(pi.timeline())
        (keep / "nepenthes.log").write_text(pi.log())
        shutil.copy(pi.output, keep / "output.txt") if pi.output.exists() else None


@pytest.fixture
def pi(make_pi):
    return make_pi()
