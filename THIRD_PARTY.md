- `machine.py` is adapted from [OpenTagViewer](https://github.com/parawanderer/OpenTagViewer), MIT, Copyright (c) 2025 Shane B.
- `vendor/findmy` is [parawanderer's fork of FindMy.py](https://github.com/parawanderer/FindMy.py) at `37d5ca0`, MIT. Changed to import `anisette` and `bs4` only on use, which saves memory.
- `vendor/machoadi` is the engine from [os-findmy-e](https://github.com/parawanderer/os-findmy-e) at `595d398`, GPL-2.0-only, with one addition (below). It runs as a separate process.
- Apple's CoreADI library is downloaded from Apple and not part of this repository.

Change to `machoadi`: `mac_anisette.py` gained the `sync` command, after `resync.py` from the same project.
