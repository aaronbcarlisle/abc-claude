---
paths:
  - "**/*.py"
---

# Python

- No `except Exception` or bare `except` below a top-level entry point. Ruff's `BLE001` flags them where the repo enables it.
- Don't wrap DCC or ShotGrid modules (`maya.cmds`, `pymxs`, `unreal`, `sd`, `shotgun_api3`) in a Protocol or wrapper class just to test them. Keep the DCC calls in thin functions and test the logic around them.
- A module of functions before a class; a `@dataclass` before a hand-written `__init__`.
- Type hints on public functions; skip them on obvious locals.
