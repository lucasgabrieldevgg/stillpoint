"""Windows port of Respiro.

The Linux package (`respiro.collector`, `.manager`, `.director`, `.ui`) is not
imported from here: the port reuses only the pure data shapes (`Regras`,
`Decisao`) of `respiro.director`, and only when they import cleanly.

Every module in this package must import on any OS (see `platform_check`);
the Win32 API is touched lazily, inside `_api`, so unit tests can replace it.
"""
