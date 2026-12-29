"""Application services: the use cases the API, console and SDK all share.

Routes stay thin on purpose. Everything that decides something lives either in
``muster.core`` (pure rules) or here (rules plus the journal), so the same behaviour is
reachable from HTTP, from the chat apps and from the CLI without being reimplemented.
"""
