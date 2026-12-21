# Fixtures: what Proxer 0.12 carried

The modules, images and base set that were part of Proxer up to 0.12, in the layout of the hub
repository ([docs/hub.md](../../../docs/hub.md), section 1): `modules/<id>/`, `images/<id>.yaml`,
`sets/<id>.yaml`. Proxer ships none of them any more, so a test that needs some installs them from
here (`tests/hub012.py`), and `conftest.py` fills every workspace a test creates.

They are fixtures: a test of the engine relies on what they do, so they change only together with
the tests. The modules people install live in the hub repository and move on there. The tests of the
hub client itself use `tests/hub/` and `fakehub.py`.
