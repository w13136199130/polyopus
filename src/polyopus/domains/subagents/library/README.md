# Vendored subagent library

Selected Chinese subagent definitions are copied unmodified from the
open-source Octop repository, used under the MIT License (see `LICENSE`).

- Source: https://github.com/TencentCloud/Octop
- Library path: `src/octop/infra/agents/subagents/library/zh/`
- Imported: 2026-12-08
- Scope: 49 definitions across engineering, design, testing, security,
  product, project management, marketing, sales, finance, academic, GIS,
  game development, paid media, support, specialized, HR, legal,
  supply-chain, and spatial computing.

The files are data only: PolyOpus parses the YAML frontmatter
(`name`, `description`, `color`, `emoji`) and uses the Markdown body as the
subagent instructions when the entry is installed. They are not executed.

Rotate or extend this set by copying more files from the source path; the
catalog loader (`polyopus/domains/subagents/catalog.py`) picks up every
`library/zh/<division>/<slug>.md` automatically.
