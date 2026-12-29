"""The web console: the sign screen, the cards and the scoreboard.

Server-rendered on purpose. These three screens are where human attention is spent, so
they must load fast, work without client-side state, and show the same facts the
journal holds -- the card a reviewer sees is rendered from the stored diff, not from
anything the agent said.
"""
