---
paths:
  - "**/*.cpp"
  - "**/*.cc"
  - "**/*.cxx"
  - "**/*.h"
  - "**/*.hpp"
  - "**/*.hh"
---

# C++

- In Unreal code, default to Epic's coding standard (type prefixes, `b` for bools, braces on their own line, tabs). Outside Unreal, follow the repo's style.
- Pass non-trivial types (`TArray`, `FString`, `std::vector`, `std::string`) by `const&`, or as `TArrayView` / `FStringView` / `std::span` / `std::string_view`. `MoveTemp` / `std::move` when handing ownership over.
- `Reserve()` before filling a container of known size.
- A value member or `TUniquePtr` / `std::unique_ptr` before `TSharedPtr` / `std::shared_ptr`. Shared ownership needs a second owner that exists today.
- Delegates and events before polling in `Tick`.
- No `virtual` without a second override that exists today.
- Header comments are one or two lines: what the function is for, not a narration of its behaviour.
