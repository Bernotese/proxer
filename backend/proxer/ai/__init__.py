"""The AI mode: a small language model on a container of its own, and the chat that asks it.

contract.py   the tools and the system prompt the model was trained with. Never changed without a new model
guard.py      what is checked before a proposal of the model becomes a card
model.py      asks the model, over the SSH connection to its machine
view.py       what the model sees of the homelab, and the answers of its reading tools
hubsearch.py  finds modules, apps and images the way people ask for them
cards.py      from a proposal to a card, and what happens when a person confirms it
chat.py       the conversations: one question is up to five rounds with the model
intro.py      the opening of the daily summary
switch.py     on and off: the machine, its run, the state
api.py        the routes (/api/ai)

The model only ever proposes. Everything it reads and everything a confirmed card does is a request to Proxer's own API
with the session of the person who is logged in, so roles, machine groups and the audit log hold here as well.
"""
