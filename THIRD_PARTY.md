- `machine.py` is adapted from [OpenTagViewer](https://github.com/parawanderer/OpenTagViewer), MIT, Copyright (c) 2025 Shane B.
- `vendor/findmy` is [parawanderer's fork of FindMy.py](https://github.com/parawanderer/FindMy.py) at `37d5ca0`, MIT. Changed to import `anisette` and `bs4` only on use, which saves memory.
- `vendor/machoadi` is the engine from [os-findmy-e](https://github.com/parawanderer/os-findmy-e) at `595d398`, GPL-2.0-only, with one addition (below). It runs as a separate process.
- Apple's CoreADI library is downloaded from Apple and not part of this repository.

Change to `machoadi`: `mac_anisette.py` gained the `sync` command, after `resync.py` from the same project.

## OpenTagViewer license

```text
MIT License

Copyright (c) 2025 Shane B.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

```
