# The test hub

A small hub in the layout of the hub repository ([docs/hub.md](../../../docs/hub.md), section 1), for
tests only: `modules/<id>/`, `images/<id>.yaml`, `sets/<id>.yaml`. Proxer ships no modules and no
images itself, so a test that needs some installs them from here (`tests/testhub.py`).

The modules are the ones Proxer 0.12 carried, as they were then. They are fixtures: a test of the
engine relies on what they do, so they change only together with the tests. The modules people
install live in the hub repository and move on there.
