# Code style

- Write the simplest code that solves the task as asked. No speculative options, flags, config or extension points.
- Prefer a plain function and a plain data type (dataclass, struct, record). Add a class only when it holds state across calls.
- No base class, interface, Protocol, factory or manager until two concrete implementations exist today. One implementation plus a test fake is not two.
- Let errors propagate. Catch only a named exception you can handle here, and handle it. Never catch to log and continue, return a default, or fall back silently. A top-level entry point (CLI main, command handler, UI callback) may catch broadly to report the error with its full traceback.
- No validation or null checks for values the caller or the type system already guarantees.
- Comments say why, not what, in one line where possible. Never cite plan, spec, phase, task or requirement ids in code or comments; they go in the commit message.
- Match the surrounding code's idiom, naming and comment density. Change only the lines the task needs.
- Style precedence: the repo's linter and formatter config, then the surrounding code, then the language default named in the language rules (PEP 8, Epic's coding standard).
- When a simpler design means pushing back on a plan, a spec or a review comment, say so instead of complying.
