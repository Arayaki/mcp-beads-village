# User Requirements

## Scope
- Fix ALL issues found in deep-dive (critical, medium, minor)
- Full refactor server.py into modules
- Add comprehensive tests (TDD approach)
- Clone beads (Go), beads-rust, and agent-mail repos for context
- Upgrade to support BOTH beads (Go CLI) and beads-rust
- Fix version mismatch (npm 1.3.3 vs pyproject 1.3.0)

## Approach
- TDD: Red → Green → Refactor
- Full: fix + refactor + tests

## Key additions beyond original issues
1. Support beads-rust as alternative backend
2. Clone external repos for accurate context
3. Comprehensive test coverage for server.py
