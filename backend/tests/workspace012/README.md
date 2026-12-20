# Fixture: a workspace of Proxer 0.12

`workspace/` is a workspace as Proxer 0.12.0 leaves it (without `.git` and `.proxer`), written by
`make.py` with a checkout of 0.12.0. `expected/<machine>.txt` holds the module steps each machine got
then, rendered by 0.12.0 with the modules it carried. `images-seeded` is the marker 0.12 kept in
`.proxer/`.

`test_hub_migration.py` starts today's Proxer on a copy: the modules the workspace uses are copied into
it from the hub snapshot, and every machine must get exactly the steps in `expected/`.

Do not edit the files by hand: they are what an old version wrote.
