import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))


def pytest_configure(config):
    config.addinivalue_line("markers", "empty_workspace: the workspace stays as Proxer creates it, without the "
                                       "modules and images of tests/hub012/")


@pytest.fixture(autouse=True)
def seeded_workspace(request, monkeypatch):
    """Proxer ships no modules and no images: a new workspace is empty. Tests of the engine and the API need
    some, so every workspace a test creates is filled from tests/hub012/ (what Proxer 0.12 carried, see hub012.py) right
    after it was created. ``@pytest.mark.empty_workspace`` leaves it empty."""
    if request.node.get_closest_marker("empty_workspace"):
        return
    import hub012

    from proxer.store import Store

    init = Store.init

    def seeded_init(self) -> None:
        fresh = not (self.root / "proxer.yaml").exists()
        init(self)
        if fresh:
            hub012.seed(self)

    monkeypatch.setattr(Store, "init", seeded_init)


@pytest.fixture(autouse=True)
def quiet_network(monkeypatch):
    """No test asks the real network whether an address is in use; ``quiet_network`` is what answers. Container
    registries do not answer at all, unless a test gives the client a transport."""
    import httpx

    from proxer import ipam
    from proxer import logos as logos_
    from proxer.engine import imageversions

    def offline(request):
        raise httpx.ConnectError("no network in tests", request=request)

    init = imageversions.Registry.__init__
    monkeypatch.setattr(imageversions.Registry, "__init__",
                        lambda self, transport=None, addresses=None: init(
                            self, transport or httpx.MockTransport(offline), addresses))

    logos_init = logos_.Logos.__init__
    monkeypatch.setattr(logos_.Logos, "__init__", lambda self, path, transport=None: logos_init(
        self, path, transport or httpx.MockTransport(offline)))
    alive: set = set()
    monkeypatch.setattr(ipam, "answering", lambda addresses: {ip for ip in addresses if ip in alive})
    return alive
