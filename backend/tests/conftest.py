import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


def pytest_configure(config):
    config.addinivalue_line("markers", "empty_workspace: the workspace stays as Proxer creates it, without the "
                                       "modules and images of the test hub")


@pytest.fixture(autouse=True)
def test_hub(request, monkeypatch):
    """Proxer ships no modules and no images: a new workspace is empty. Tests of the engine and the API need
    some, so every workspace a test creates is filled from the test hub (tests/hub/, see testhub.py) right
    after it was created. ``@pytest.mark.empty_workspace`` leaves it empty."""
    if request.node.get_closest_marker("empty_workspace"):
        return
    import testhub

    from proxer.store import Store

    init = Store.init

    def seeded_init(self) -> None:
        fresh = not (self.root / "proxer.yaml").exists()
        init(self)
        if fresh:
            testhub.seed(self)

    monkeypatch.setattr(Store, "init", seeded_init)
