<p align="center">
  <a href="https://hawkfry.com"><img src=".github/assets/banner.png" alt="Looker to Omni Migration Toolkit by Hawkfry" width="100%"></a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache_2.0-71eaed?style=flat-square&labelColor=222222" alt="Apache 2.0 licence"></a>
  <a href="https://docs.claude.com/en/docs/claude-code/overview"><img src="https://img.shields.io/badge/built_for-Claude_Code-5a8aa5?style=flat-square&labelColor=222222" alt="Built for Claude Code"></a>
  <a href="https://omni.co"><img src="https://img.shields.io/badge/target-Omni-74a1b7?style=flat-square&labelColor=222222" alt="Target: Omni"></a>
  <a href="https://hawkfry.com"><img src="https://img.shields.io/badge/built_by-Hawkfry-e4eff0?style=flat-square&labelColor=222222" alt="Built by Hawkfry"></a>
</p>

<p align="center">
  <b>Map, plan and migrate your Looker estate to Omni.</b><br>
  Agent skills and a review-first converter for tracing dependencies, sizing the work, planning the target model and generating Omni model files from LookML.
</p>

---

## What You Get

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="https://hawkfry-group.github.io/looker-omni-migration-toolkit/examples/sample-erd.html"><img src=".github/assets/sample-erd.png" alt="Interactive explore ERD"></a>
      <p><b><code>/looker-erd</code></b><br>Every explore and the views it joins, scored by risk. Click a node to trace its relationships.</p>
    </td>
    <td width="50%" valign="top">
      <a href="https://hawkfry-group.github.io/looker-omni-migration-toolkit/examples/sample-sankey.html"><img src=".github/assets/sample-sankey.png" alt="Dashboard lineage Sankey"></a>
      <p><b><code>/sankey-diagram</code></b><br>Dashboards flowing into explores and views, filtered by priority. Find the explores that carry the most content.</p>
    </td>
  </tr>
</table>

Both examples are real output, generated from Looker's public [thelook eCommerce](https://github.com/looker-open-source/thelookevent) project. Click either screenshot to open the live, interactive version: [ERD](https://hawkfry-group.github.io/looker-omni-migration-toolkit/examples/sample-erd.html) · [Sankey](https://hawkfry-group.github.io/looker-omni-migration-toolkit/examples/sample-sankey.html). Source details are in [examples/README.md](examples/README.md).

The toolkit also includes **`looker-to-omni-migrator`**, a Python CLI and agent skill that turns scoped LookML views and explores into reviewable Omni views, query views, topics and relationships. Unsupported or ambiguous logic is flagged as **MANUAL ACTION REQUIRED** instead of being guessed.

## Quick Start

### Install as a Claude Code Plugin

Run Claude Code inside your Looker repository and install the toolkit:

```
/plugin install looker-omni-migration --marketplace Hawkfry-Group/looker-omni-migration-toolkit
```

On older Claude Code versions, add the marketplace first:

```
/plugin marketplace add Hawkfry-Group/looker-omni-migration-toolkit
/plugin install looker-omni-migration@looker-omni-migration
```

### Install for Codex, Copilot, Gemini CLI and Other Agents

The skills follow the open `SKILL.md` format, so any [skills.sh](https://skills.sh) compatible agent can load them:

```bash
npx skills add Hawkfry-Group/looker-omni-migration-toolkit
```

### Or Clone and Run

You need [Claude Code](https://docs.claude.com/en/docs/claude-code/overview) or another `SKILL.md` compatible agent, your Looker repository (LookML), and optionally your Omni model repository. The migrator needs Python 3.9 or later.

```bash
# 1. Clone the toolkit
git clone https://github.com/Hawkfry-Group/looker-omni-migration-toolkit.git
cd looker-omni-migration-toolkit

# 2. Point it at your repositories
ln -s /path/to/your/looker-repo ./looker
ln -s /path/to/your/omni-repo ./omni

# 3. Start Claude Code
claude
```

Then run a skill:

```
/looker-erd ./looker/your_model
/materialization-review ./looker/your_model
/sankey-diagram ./dashboard-explore-mapping.md
```

To generate Omni model files, ask your agent to use `looker-to-omni-migrator`, or run its CLI directly after installing its Python requirements:

```bash
pip install -r skills/looker-to-omni-migrator/requirements.txt
python skills/looker-to-omni-migrator/scripts/migrate.py \
  --view users --phase 0 --owner "Team A" --dry-run
```

The symlinks and the `migration/` folder (your scope CSV and generated Omni files) are gitignored, so your client code never ends up in this repo.

## The Toolkit

### Skills

| Skill | What It Does |
|-------|--------------|
| `/looker-erd` | Interactive ERD of explores and views, colour-coded by risk, with join counts and `extends` inheritance |
| `/materialization-review` | Decides which joins to pre-materialize in the warehouse and which to keep lazy, then suggests an Omni topic structure |
| `/sankey-diagram` | Dashboard → Explore → View lineage, with priority filters, LookML vs UGC toggles and an explore ranking |
| `looker-to-omni-migrator` | Converts LookML views and explores into Omni views, query views, topics and relationships, scoped by a CSV, with a review report per view |
| `looker-to-omni-content-migrator` | Migrates Looker dashboards and Looks into strictly topic-backed Omni v2 Dashboards or topic-backed Omni Apps under a mirrored `migration/` folder tree, with locked golden contracts, workbook-scoped custom fields, cell-by-cell parity checks, and headless PNG renders |

### Migrating Views and Explores

`looker-to-omni-migrator` does the conversion once you have a plan. A CSV lists the fields to move in each phase; the skill writes `{view}.view.yaml` (or `{view}.query.view` for derived tables), `{explore}.topic.yaml` and `{explore}.relationships`, plus a migration report for every run. It also lists Looker access grants for manual recreation in Omni. Anything it cannot translate safely is surfaced as MANUAL ACTION REQUIRED. It needs Python 3.9 or later:

```bash
pip install -r skills/looker-to-omni-migrator/requirements.txt
```

Then ask your agent: *"Use the looker-to-omni-migrator skill to migrate the users view for phase 0, owner Team A."* Or run the CLI yourself from the toolkit root, where the `looker` symlink lives (relative paths and the `migration/staging/` output resolve against the current directory):

```bash
python skills/looker-to-omni-migrator/scripts/migrate.py --view users --phase 0 --owner "Team A" --dry-run
```

See the [skill README](skills/looker-to-omni-migrator/README.md) for scope rules, flags and limitations.

### Migrating Dashboards and Looks (Content Migrator v1)

`looker-to-omni-content-migrator` moves Looker dashboards and standalone Looks onto migrated Omni topics using a three-phase workflow (locked Looker golden capture, governed v2 Dashboard or Omni App deployment under a mirrored `migration/` folder tree, and deterministic parity plus headless PNG verification). It uses Python 3.9+ standard library only:

```bash
python3 skills/looker-to-omni-content-migrator/scripts/migrate_content.py capture \
  --dashboard 101 --window "2026/01/01 to 2026/01/08" --output ./contracts/dash_101
python3 skills/looker-to-omni-content-migrator/scripts/migrate_content.py plan \
  --ir ./contracts/dash_101/ir.json
python3 skills/looker-to-omni-content-migrator/scripts/migrate_content.py folders \
  --ir ./contracts/dash_101/ir.json --dry-run
```

See the [content migrator README](skills/looker-to-omni-content-migrator/README.md) for routing rules, workbook-model extensions, and verification checks.

### Agents

| Agent | What It Does |
|-------|--------------|
| `lookml-docs-expert` | Checks LookML syntax and patterns against the official Looker docs |
| `omni-docs-lookup` | Checks Omni modelling, admin and API questions against the official Omni docs |

### Queries

**`system_activity_tile_count.sql`** (shipped inside the `sankey-diagram` skill, linked from `queries/`) fills the gap LookML cannot. Run it against Looker System Activity to get tile counts, owners and legacy flags, and to find the user-built (UGC) dashboards that never appear in the repo. Read the header comment first: as written it returns only performance-flagged dashboards and stops at 100 rows.

### Templates

**`migration-advisory.md`** is a report template for writing up a migration assessment.

## How It Fits a Migration

```mermaid
flowchart LR
    A["<b>Analyse</b><br/>ERD · risk · lineage"] --> B["<b>Plan</b><br/>group by explore<br/>materialize · prioritise"]
    B --> C["<b>Migrate</b><br/>views → explores → content"]
    C --> D["<b>Validate</b><br/>compare · test · UAT"]
    classDef hf fill:#222222,stroke:#71eaed,color:#ffffff
    class A,B,C,D hf
```

1. **Analyse.** Run `/looker-erd` to see every explore and its risk. Run `/sankey-diagram` to see which dashboards depend on which explores. Run the System Activity query to catch everything the repo cannot show.
2. **Plan.** Group content by shared explores. Start with green (low risk) explores to prove the approach. Run `/materialization-review` to decide what moves into the warehouse first.
3. **Migrate.** Define the fields, phase and owner in the scope CSV. Convert shared views first (`dim_date`, `dim_customer`), then explores in dependency order. If explore A extends B, migrate B first. Review every generated report and resolve each MANUAL ACTION REQUIRED item before promotion.
4. **Validate.** Load the generated model files into an Omni branch, compare source and target, then test content against the migrated topics. The converter does not validate against a live Omni instance.

## Reading the Output

### Risk Scoring

| Risk | Lines | Joins | Approach |
|------|-------|-------|----------|
| 🔴 Critical | > 500 | > 50 | Migrate last, test thoroughly |
| 🟠 High | > 200 | > 20 | Careful review, phased approach |
| 🟡 Medium | > 100 | > 10 | Standard migration |
| 🟢 Low | otherwise | | Migrate first, prove the approach |

An explore must exceed both thresholds to reach a tier.

### Materialization Review

- **Always-fire joins:** anything in `required_joins` costs you on every query
- **Shared derived tables:** derived tables reused across explores rebuild per query
- **Complex join conditions:** multi-field `sql_on` blocks worth flattening before the semantic layer
- **Keep-as-lazy list:** UNNEST expansion, simple foreign key joins, rarely used dimensions
- **Omni topic mapping:** a suggested topic structure built on the materialized tables

### Sankey Coverage

> [!WARNING]
> The Sankey can only map dashboards defined in LookML. Dashboards built in the Looker UI are not in the repo, and on a mature estate they often outnumber the LookML ones. Run `queries/system_activity_tile_count.sql` before treating the diagram as the full picture.

Add a `dashboard-complexity.csv` next to the generated HTML to override the calculated H/M/L/XS rating for any dashboard.

## Optional: Project Tracking and Agent Memory

A Looker migration runs for weeks and produces a lot of decisions: which explores were merged, which joins were materialized, which dashboards were retired rather than rebuilt. The toolkit does not store any of that for you. We recommend connecting one of these so Claude can read and record migration state across sessions:

- **Linear** (what we use): add the [Linear MCP server](https://linear.app/docs/mcp) and track each explore or dashboard group as an issue. Claude can pick up where the last session left off, link `/materialization-review` findings to issues, and update status as content moves.
- **Your own tracker or memory system:** any MCP server that gives Claude somewhere durable to read and write works the same way (Jira, GitHub Issues, Notion, or a plain `MIGRATION_LOG.md` committed alongside your Omni repo).

The bundled agents only get read and web tools. To let them write to your tracker, add those tools to the `tools:` line in `agents/*.md`.

## Contributing

Issues and pull requests are welcome. Open one on [GitHub](https://github.com/Hawkfry-Group/looker-omni-migration-toolkit/issues).

## License

[Apache License 2.0](LICENSE). Copyright 2026 Hawkfry Group Ltd; see [NOTICE](NOTICE).

---

<p align="center">
  <a href="https://hawkfry.com"><b>Hawkfry</b></a> is a consortium of independent data specialists.<br>
  We migrate BI estates, build semantic layers and put AI to work on real data.<br>
  <a href="https://hawkfry.com">hawkfry.com</a>
</p>
