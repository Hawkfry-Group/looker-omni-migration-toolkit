# Troubleshooting

Exit code `2` means the command line is wrong; `1` means the inputs or the conversion failed (detected before any file of that view or explore is written; only an I/O error while writing, or a failing `--explore-analysis` after the view is written, can leave files from the run); `0` means success, but read any MANUAL ACTION REQUIRED items.

## Argument errors (exit 2)

```
scripts/migrate.py: error: --view requires both --phase and --owner
scripts/migrate.py: error: --explore-analysis can only be used with --view
```

Also: no mode, two modes at once, or an unknown flag. Fix the command:

```bash
python scripts/migrate.py --view order_items --phase 0 --owner "Data Team"
```

Quote owners with spaces: `--owner "Data Team"`, not `--owner Data Team`.

## Input errors (exit 1)

### CSV file not found

```
❌ Error: CSV file not found: .../migration/views.csv
```

The default is `migration/views.csv`. A relative `--csv` is looked up in the current directory, then the skill directory. Try the sample: `--csv examples/migration.csv`.

### Looker repository not found

```
❌ Error: Looker repository not found: looker
```

The default `--looker-repo` is `./looker`, relative to where you run the command. Pass your LookML project path, or `examples/simple/thelook` for the sample.

### No CSV rows found

```
Error: No CSV rows found for owner=Team A, phase=0, view=users
```

- The owner must match exactly: `"Team A"` does not match `"team a"` or `"Team A "`.
- The phase must match (`P0` and `0` are equivalent).
- The `view` value must match the LookML `view:` name.
- A view with no fields of its own (it only extends other views) and a template view do not need CSV rows.

```bash
grep ",users," migration/views.csv
```

### Looker view not found

```
Error: Looker view 'ghost' not found in examples/simple/thelook (searched every *.lkml file recursively)
```

Check the name and `--looker-repo`. Every `*.lkml` file is searched, whatever the folder layout.

```bash
grep -rn "view: *ghost\b" /path/to/looker
```

### Explore not found

```
Error: Explore 'nope' not found in Looker repository
```

Explores are found in any `*.lkml` file, including model files.

### Duplicate definitions

A view, explore or access grant name defined in more than one file stops the run, listing every file that defines it (one per line for a view), so you can decide which to rename. This often means two models define the same view; `include:` statements are not used to choose between them. Rename or remove one copy, or point `--looker-repo` at a narrower folder.

### Table name cannot be parsed

A `sql_table_name` with Liquid, `${other_view.SQL_TABLE_NAME}`, more than three dot-separated parts, or other unparseable content fails the view. Migrate that view by hand or simplify the LookML.

### SQL_TABLE_NAME cannot be substituted

In derived table SQL, `${view.SQL_TABLE_NAME}` is replaced when `view` has a literal `sql_table_name` (by the table name) or is itself a derived table (by `${view}`). The error names the case that blocked it: the view is a template, reads itself (directly or through other derived tables), was not found under `--looker-repo`, is defined more than once, has a templated table name, has no `sql_table_name`, or has refinements. Write the table (or the inlined SQL) into the derived table by hand.

### Native derived table not supported

`bind_filters`, `bind_all_filters`, `derived_column`, a field selected twice, or an untranslatable filter in an `explore_source` fails the view. Write the query view by hand; see [../docs/QUERY_VIEWS.md](../docs/QUERY_VIEWS.md).

### Merge problems

- `--omni-source-repo not found: ...`: the path does not exist.
- `More than one existing Omni view for users in ...`: two files match; narrow `--omni-source-repo`.
- `Existing Omni view ... could not be parsed`: fix or remove the existing file. It is never overwritten.
- The merged view failed validation (a self-reference, a reference to a missing field, more than one primary key, or a name used by both a dimension and a measure): nothing is written. Fix the existing Omni view and re-run.
- `existing field `email` holds Looker field `customer_email` (tag `from_looker__customer_email` ...) but the LookML now also defines a field named `email``: an earlier run merged `customer_email` into `email`, and LookML now has its own `email`. Rename one of the two fields in LookML, or remove the `from_looker__customer_email` tag from `email` in the Omni view, then re-run. Nothing is written.
- `Looker field ... is tagged ... on both ...`: the same `from_looker__<field>` tag is on two fields of the existing view; remove one.
- `the existing view sets catalog ...`: the existing view names a catalog the LookML does not; resolve it in the Omni view or use a 3-part `sql_table_name`.

### Config problems

`Config file not found: ...` or `Config file ... could not be read: ...`: check the `--config` path and the YAML syntax. Without `--config`, built-in defaults are used.

## Successful runs with manual items (exit 0)

The console ends with `⚠️ COMPLETED WITH N ITEM(S) NEEDING MANUAL ACTION` and lists them. Common ones:

| Item | What to do |
|------|------------|
| `CSV field 'x' (dimension) not found in Looker view v` | Fix the CSV row or the field name |
| `Field access grants copied; define them in the Omni model: ...` | Define the grants and user attributes in Omni |
| `...: MANUAL ACTION REQUIRED: dimension type 'tier' has no automatic Omni conversion` | Rebuild the field by hand |
| `...: MANUAL ACTION REQUIRED: filter ... cannot be translated automatically` | Rewrite the filter in Omni syntax by hand |
| `...: MANUAL ACTION REQUIRED: Looker measure type 'running_total' has no automatic Omni conversion` | Rebuild with an Omni calculation or table calculation |
| `Custom value_format '...' not migrated; set an Omni format manually` | Pick an Omni format |
| `No primary key dimension in the final view` | Add the key to the CSV and re-run, or set `primary_key: true` |
| `View is refined in ...; refinements are not applied` | Apply the refinement by hand |
| `View extends ...; inherited fields are not included (...)` | A parent view is missing, defined twice, or supplies a field of another kind under the same name (the reason is in brackets). Point `--looker-repo` at the whole project, or copy the fields |
| `CSV fields inherited through extends are not written in ...` | The rows name fields a parent view defines. List them in the CSV under that parent and migrate it |
| `...: depends on inherited field x (from view p), which is not migrated` | The parent view cannot convert `x`. Fix it there first |
| `No CSV rows for template view ...` | The template was migrated with every field hidden. Add its fields to the CSV under the template's name |
| `...: MANUAL ACTION REQUIRED: sql uses Liquid that is not converted automatically: ...` | The constructs named have no exact Omni equivalent (an `{% if %}` that adds or removes SQL, a tag inside a longer quoted string, an unresolved reference, ...). Rewrite that SQL by hand with Omni Mustache |
| `the derived table sql uses Liquid that is not converted automatically: ...` (exit 1) | Same, for a derived table: the view is not written. Migrate it by hand |
| `...: the branches of the CASE have different types in the LookML ...` | The field is written, and a warehouse that needs one type refuses it. Cast the branches named to the type of the others, for example `CAST(${created[date]} AS VARCHAR)` |
| `User attributes used in translated SQL; create them in Omni: ...` | Create each user attribute in Omni under the same name |
| `x: \`type: column\` quotes the value as an identifier ...` | Check each allowed value of the parameter is a full column or `schema.table` name |
| `...: the \`type: unquoted\` parameter is used both as an identifier and as a quoted string ...` | An Omni filter-only field has one type. Split the parameter in two, or rewrite the SQL by hand |
| `Join x (NOT migrated): sql_on uses Liquid...` | Write the relationship by hand |
| `Join x: column without a view` | The join compares a bare column (`AND is_active = TRUE`). Omni rejects it: write `${view.field}` in the relationship |
| "No such view" on a derived table that reads another one | Upload the inner view, then upload this view again |
| `Filter fields added to the topic fields:` | A required filter was on a field the explore hides. Users can now see that field |
| `Unresolved field references` | A `${alias.field}` in a join condition or a row restriction names a field the aliased view does not have. Fix the reference in the topic |
| `Alias references not verified` | The view behind an alias is not under `--looker-repo`, or is defined twice. Check the references by hand |
| `Cross-view fields needing attention` | A field that references a join alias could not be converted or checked, or carries access grants. Write it in the topic's `views:` block by hand, or define the grants |
| `Parameters that do not reach an alias` | Fields read a parameter or filter of their own view, and the topic knows the view by an alias made with `join_to_view_as`. Run without `--relationships-file`, or rename the alias, so that the topic can declare it with `extends:` |
| `Default values that do not reach a derived table` | Through an alias, Omni fills in a picked value and not the default. Set the value on each dashboard and saved query that uses the topic |
| `Join alias x has the name of another view` | Check that the alias means the joined view inside the topic |
| `always_filter (NOT carried)` | The expression is outside the translated forms, or has no value. Add a `default_filters` entry with `required: true` to the topic by hand |
| `Named date periods (verify)` | A required filter was written as `is: <period>`. Only `last month` was confirmed on a live Omni instance; check the others return the Looker date range |
| `Explore field restriction (NOT carried)`, `Join field restriction on x (NOT carried)` | The `fields:` list could not be resolved with confidence (the item gives the reason). Restrict the topic `fields:` by hand |
| `Field restrictions (carried)` | Check the fields exist under these names in Omni. Omni rejects a query that uses a restricted field, where Looker hides the field |
| `always_filter (carried)` | Check the required default filter returns the same rows, and that the field has that name in Omni |
| `Explore inheritance (extends)` ... `were not merged` | A parent explore is missing, declared twice or circular. Point `--looker-repo` at the whole project, or merge by hand |
| `Explore inheritance (extends, merged)` | Migrate the parent explores too, so the topics in `extends:` exist |
| `Template topic is not extended` | The explore has `extension: required` but nothing extends it. Extend the topic or drop it |

## Other issues

### A field I did not list is in the output

Either it is hidden (`in_omni_in_looker_not_csv`) because every convertible field of the view is written, or it is visible with `auto_dependency` because an in-scope field references it.

### A field I listed is missing

It could not be converted, or it depends on a field that could not be. Look under Notes / Risks and Not Converted in the report.

### A field references `${created_date}` and is missing

References to the `date` and `raw` timeframes are rewritten (`${created[date]}`). A reference to another timeframe (`${created_month}`) is reported, not rewritten, because Looker renders it as a string or an integer and Omni as a date. Rewrite the SQL by hand with the Omni timeframe that keeps the comparison correct.

### A field that references another view is missing from the view file

A field whose SQL names a join alias (`${shop.store_name}`) is listed under "Topic-scoped fields" in the view report. It is written by `--explore`, in the `views:` block of each topic that declares the alias.

### An average has no decimals in Omni and has them in Looker

The column holds whole numbers, the query joins another view, and the warehouse divides integers as integers (seen on Redshift). Set `average_cast_type` in the `--config` file and run the view again. See `config/migration_config.example.yaml` for the side effect.

### Two explores have the same name

Topic names must be unique in an Omni model. Migrate each with `--topic-prefix` (a name, or `model` for the Looker model file that holds the explore).

### Earlier output was changed

A view run merges into the existing `{view}.view.yaml` in `--omni-repo`. Delete it first to start fresh.

### The relationships file disappeared

Explore runs now write the join definitions inside `{explore}.topic.yaml` (under `relationships:`) and remove a `{explore}.relationships` left by an earlier run. Pass `--relationships-file` to keep the separate file; in that mode a run that produces no joins removes it.

### Can't find the output files

By default: `migration/staging/views/`, `migration/staging/topics/` and `migration/staging/reports/` under the directory you ran the command from. With `--omni-repo X`, reports go to `X/../reports`.

### Omni rejects the generated YAML

The tool validates against its own models, not a live Omni instance. Check the syntax in [../rules/model_details_omni.md](../rules/model_details_omni.md) and the Omni docs (<https://docs.omni.co>), and report the case on GitHub.

## Getting help

- Preview any run with `--dry-run`.
- Read the report for the view or explore.
- Open an issue at <https://github.com/Hawkfry-Group/looker-omni-migration-toolkit/issues> with a minimal LookML snippet, the command, and the output.

## See also

- [COMMAND_REFERENCE.md](COMMAND_REFERENCE.md)
- [CSV_REFERENCE.md](CSV_REFERENCE.md)
