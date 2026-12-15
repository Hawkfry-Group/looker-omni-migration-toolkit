"""
Liquid `{% if %}` that compares a parameter with fixed values, written as a
SQL CASE, and the conditionals that stay manual because a CASE is not the
same thing. Unit tests on SQL strings, then fields and derived tables of a
small LookML project in tmp_path.
"""

import textwrap

import pytest

from conftest import SKILL_ROOT, load_yaml
from lib.liquid_translator import LiquidContext, LiquidField, translate_liquid
from lib.orchestrator import MigrationOrchestrator
from lib.picker_case import branch_problem

FIELDS = {
    'level': LiquidField(view='stores', name='level', kind='parameter', looker_type='unquoted', origin='stores',
                         omni_type='string'),
    'mode': LiquidField(view='stores', name='mode', kind='parameter', looker_type='string', origin='stores',
                        omni_type='string'),
    'limit': LiquidField(view='stores', name='limit', kind='parameter', looker_type='number', origin='stores',
                         omni_type='number'),
    'col': LiquidField(view='stores', name='col', kind='parameter', looker_type='unquoted', origin='stores',
                       omni_type='column'),
    'opened': LiquidField(view='stores', name='opened', kind='dimension_group', looker_type='time', origin='stores',
                          timeframe='date'),
    'size': LiquidField(view='stores', name='size', kind='dimension', looker_type='number', origin='stores'),
    'city': LiquidField(view='stores', name='city', kind='dimension', looker_type='string', origin='stores'),
}
CONTEXT = LiquidContext(field=lambda ref: (FIELDS[ref.split('.')[-1]], None) if ref.split('.')[-1] in FIELDS
                        else (None, f"`{ref}` is not a field"))
LEVEL = "{{ filters.stores.level.value }}"


def convert(sql):
    translation = translate_liquid(sql, CONTEXT)
    assert translation.sql is not None, translation.reason
    return translation


def refused(sql):
    translation = translate_liquid(sql, CONTEXT)
    assert translation.sql is None, translation.sql
    return translation.reason


class TestConverted:
    def test_whole_field(self):
        translation = convert("{% if level._parameter_value == 'country' %} ${country}\n"
                              "{% elsif stores.level._parameter_value == \"city\" %} ${city} || '!'\n"
                              "{% else %} 'all' {% endif %}")
        assert translation.sql == (f"CASE\n  WHEN {LEVEL} = 'country' THEN ${{country}}\n"
                                   f"  WHEN {LEVEL} = 'city' THEN (${{city}} || '!')\n  ELSE 'all'\nEND")
        assert [f.name for f in translation.fields] == ['level', 'level']
        assert any("every branch returns the same type" in line for line in translation.translated)

    def test_no_else_on_one_line(self):
        assert convert("{% if level._parameter_value == 'a' %}x{% endif %}").sql == f"CASE WHEN {LEVEL} = 'a' THEN x END"

    def test_string_parameter_is_compared_with_its_quotes(self):
        assert convert("""{% if mode._parameter_value == "'net'" %} a {% else %} b {% endif %}""").sql == (
            "CASE WHEN {{ filters.stores.mode.value }} = 'net' THEN a ELSE b END")

    @pytest.mark.parametrize("before, after", [
        ("SELECT d, ", " AS group_by FROM t"), ("SELECT ", " group_by, COUNT(*) FROM t"), ("SELECT d FROM t GROUP BY d, ", ""),
        ("SUM(a) / NULLIF(", ", 0)"), ("x * ", " + 1"), ("CASE WHEN y THEN ", " ELSE 0 END"), ("COALESCE(", ")::varchar"),
        ("DATE_TRUNC('month', ", ")"), ("SELECT d FROM t ORDER BY ", " DESC"),
    ])
    def test_where_a_value_stands(self, before, after):
        block = "{% if level._parameter_value == 'a' %} x {% else %} y {% endif %}"
        assert convert(before + block + after).sql == f"{before}CASE WHEN {LEVEL} = 'a' THEN x ELSE y END{after}"

    def test_other_liquid_in_and_around_the_branches(self):
        sql = ("SELECT {% if level._parameter_value == 'a' %} x * {% parameter limit %} {% else %} "
               "SUM(CASE WHEN z THEN 1 ELSE 0 END) OVER (PARTITION BY p, q) {% endif %} AS v "
               "FROM t WHERE {% condition city %} c {% endcondition %}")
        assert convert(sql).sql == (
            f"SELECT CASE WHEN {LEVEL} = 'a' THEN (x * {{{{ filters.stores.limit.value }}}}) ELSE "
            "(SUM(CASE WHEN z THEN 1 ELSE 0 END) OVER (PARTITION BY p, q)) END AS v "
            "FROM t WHERE {{# stores.city.filter }} c {{/ stores.city.filter }}")

    def test_two_blocks_in_one_statement(self):
        block = "{% if level._parameter_value == 'a' %} x {% else %} y {% endif %}"
        assert convert(f"SELECT {block} AS v FROM t GROUP BY {block}").sql.count("CASE WHEN") == 2

    def test_indentation_follows_the_line_the_block_starts_on(self):
        assert convert("SELECT\n    {% if level._parameter_value == 'a' %} x\n  {% else %} y {% endif %} AS v").sql == (
            f"SELECT\n    CASE\n      WHEN {LEVEL} = 'a' THEN x\n      ELSE y\n    END AS v")


class TestBranchTypes:
    def warnings(self, *branches):
        tests = ["{% if level._parameter_value == 'v0' %}"] + [
            f"{{% elsif level._parameter_value == 'v{i}' %}}" for i in range(1, len(branches))]
        return convert(' '.join(f"{test} {branch}" for test, branch in zip(tests, branches)) + " {% endif %}").warnings

    def test_the_odd_branches_are_named(self):
        warning, = self.warnings("${city}", "${opened}", "'all'", "${size}")
        assert "Most are text, these are not: date: `${opened}`; number: `${size}`" in warning
        assert "refuses the query whichever value is picked: cast them to text" in warning

    @pytest.mark.parametrize("branches", [
        ("${city}", "'all'"), ("${size}", "0"), ("${city}", "CAST(${opened} AS VARCHAR)"), ("a", "b"),
        ("${city}", "${ghost}")])
    def test_same_or_unknown_types_give_no_warning(self, branches):
        assert self.warnings(*branches) == []


class TestRefused:
    @pytest.mark.parametrize("sql, reason", [
        # Not a value: the block adds or removes SQL text
        ("WHERE a {% if level._parameter_value == 'a' %} AND b = 1 {% endif %}", "starts with `AND`"),
        ("SELECT a{% if level._parameter_value == 'a' %}, b {% endif %} FROM t", "holds `,`"),
        ("COUNT({% if level._parameter_value == 'a' %} DISTINCT {% endif %} x)", "holds `DISTINCT`"),
        ("{% if level._parameter_value == 'a' %} SELECT 1 {% else %} SELECT 2 {% endif %}", "holds `SELECT`"),
        ("SELECT {% if level._parameter_value == 'a' %} x AS v {% else %} y AS v {% endif %}", "holds `AS`"),
        ("SELECT {% if level._parameter_value == 'a' %} x v {% else %} y v {% endif %}", "looks like an alias"),
        ("SELECT {% if level._parameter_value == 'a' %} SUM(x) days {% else %} 0 {% endif %}", "looks like an alias"),
        ("SELECT {% if level._parameter_value == 'a' %} t.date v {% else %} t.time v {% endif %}", "looks like an alias"),
        ("SELECT {% if level._parameter_value == 'a' %} DATE_SUB(x, INTERVAL 1 DAY) day {% else %} y {% endif %}",
         "looks like an alias"),
        ("SELECT {% if level._parameter_value == 'a' %} d + INTERVAL 1 DAY day {% else %} y {% endif %}", "looks like an alias"),
        ("SELECT {% if level._parameter_value == 'a' %} x::date \"Day\" {% else %} y {% endif %}", "looks like an alias"),
        ("SELECT {% if level._parameter_value == 'a' %} SUM(x)total {% else %} y {% endif %}", "looks like an alias"),
        ("SELECT {% if level._parameter_value == 'a' %} date v {% else %} zone v {% endif %}", "looks like an alias"),
        ("SELECT {% if level._parameter_value == 'a' %} SUM(x) \"v\" {% else %} 0 {% endif %}", "looks like an alias"),
        ("SELECT {% if level._parameter_value == 'a' %} ${city} v {% else %} 0 {% endif %}", "looks like an alias"),
        ("SELECT {% if level._parameter_value == 'a' %} CASE WHEN x THEN 1 END v {% else %} 0 {% endif %}", "looks like an alias"),
        ("SELECT {% if level._parameter_value == 'a' %} SUM( {% else %} AVG( {% endif %} x)", "open"),
        ("SELECT {% if level._parameter_value == 'a' %} x + {% endif %} y", "ends with `+`"),
        ("{% if level._parameter_value == 'a' %} {% else %} y {% endif %}", "empty"),
        ("{% if level._parameter_value == 'a' %} x -- note\n {% else %} y {% endif %}", "SQL comment"),
        # Not where a value stands
        ("SELECT {% if level._parameter_value == 'a' %} SUM {% else %} AVG {% endif %}(x)", "before `(`"),
        ("SELECT * FROM {% if level._parameter_value == 'a' %} t {% else %} u {% endif %}", "after `FROM`"),
        ("SELECT t.{% if level._parameter_value == 'a' %}x{% else %}y{% endif %}", "after `.`"),
        ("SELECT {% if level._parameter_value == 'a' %}x{% else %}y{% endif %}_total FROM t", "before `_total`"),
        ("CAST(x AS {% if level._parameter_value == 'a' %} INT {% else %} FLOAT {% endif %})", "after `AS`"),
        ("WHERE {% if level._parameter_value == 'a' %} d > 1 {% else %} TRUE {% endif %}", "stands for a condition"),
        ("SELECT a FROM t ORDER BY {% if level._parameter_value == 'a' %} 1 {% else %} 2 {% endif %}", "column position"),
        ("DATE_TRUNC({% if level._parameter_value == 'a' %} 'month' {% else %} 'week' {% endif %}, d)", "date part"),
        # Conditions other than a parameter compared with a value
        ("{% if city._in_query %} x {% else %} y {% endif %}", "`{% if %}`"),
        ("{% if level._parameter_value != 'a' %} x {% else %} y {% endif %}", "`{% if %}`"),
        ("{% if level._parameter_value == 'a' %} x {% elsif city._in_query %} y {% endif %}", "other than a parameter value"),
        ("{% if city._parameter_value == 'a' %} x {% endif %}", "not a parameter"),
        ("{% if limit._parameter_value == '1' %} x {% endif %}", "`type: number`"),
        ("{% if col._parameter_value == 'a' %} x {% endif %}", "also used as a column name"),
        ("{% if ghost._parameter_value == 'a' %} x {% endif %}", "`ghost` is not a field"),
        # A comparison that is never true in Looker
        ("{% if mode._parameter_value == 'net' %} x {% endif %}", "never matches a `type: string` parameter"),
        ("""{% if level._parameter_value == "'a'" %} x {% endif %}""", "never matches a `type: unquoted` parameter"),
        # Malformed or nested
        ("{% if level._parameter_value == 'a' %} x", "no `{% endif %}`"),
        ("{% if level._parameter_value == 'a' %} {% if level._parameter_value == 'b' %} x {% endif %} {% endif %}", "nested"),
        ("{% if level._parameter_value == 'a' %} x {% else %} y {% elsif level._parameter_value == 'b' %} z {% endif %}",
         "after `{% else %}`"),
        ("'{% if level._parameter_value == 'a' %}x{% endif %}'", "quoted string"),
        ("F(s, $$^{% if level._parameter_value == 'a' %}abc{% else %}xyz{% endif %}_$$, '')", "where a value stands"),
    ])
    def test_reason_is_named(self, sql, reason):
        assert reason in refused(sql)

    @pytest.mark.parametrize("text", ["a", "${v.f}", "-a", "LEFT(a, 3)", "a BETWEEN 1 AND 2", "CASE WHEN a THEN b END",
                                      "a::varchar", "EXTRACT(year FROM d)", "(SELECT MAX(x) FROM t)", "'it''s, ok'",
                                      "a::double precision", "DATE '2026-01-01'",
                                      "d + INTERVAL 1 DAY", "d - INTERVAL '3' days", "a IS NOT NULL", "a IS TRUE",
                                      "NOT a", "d AT TIME ZONE tz", "a COLLATE \"de\"", "a DIV b", "t.a", "a LIKE b",
                                      "RANK() OVER w", "a NOT IN (1, 2)", "SUM(x) / 1e6", "1.5E-3 * a",
                                      "d + INTERVAL (a + 1) DAY", "INTERVAL '1' YEAR TO MONTH", "DATE \"2026-01-01\"",
                                      "a::character varying", "x & 0xFF", 'r"^a.*"', "b'ab'", "d + INTERVAL -1 DAY", "d + INTERVAL t.n DAY", "d - INTERVAL 7 * n DAY", "d - INTERVAL DAYOFWEEK(d) DAY",
                                      "d + INTERVAL ABS(n) DAY", "a MOD b", "t.days"])
    def test_complete_expressions(self, text):
        assert branch_problem(text) is None


LKML = """
view: stores {
  sql_table_name: shop.stores ;;
  parameter: level { type: unquoted allowed_value: { value: "country" } allowed_value: { value: "city" } }
  dimension: id { primary_key: yes type: number sql: ${TABLE}.id ;; }
  dimension: mixed {
    sql: {% if level._parameter_value == 'country' %} ${country} {% elsif level._parameter_value == 'city' %} ${city}
         {% else %} ${id} {% endif %} ;;
  }
  dimension: country { sql: ${TABLE}.country ;; }
  dimension: city { sql: ${TABLE}.city ;; }
  dimension: group_by {
    sql: {% if level._parameter_value == 'country' %} ${country}
         {% elsif level._parameter_value == 'city' %} ${city}
         {% endif %} ;;
  }
}
view: store_totals {
  derived_table: {
    sql: SELECT {% if stores.level._parameter_value == 'country' %} country {% else %} city {% endif %} AS group_by,
                COUNT(*) AS stores
         FROM ${stores.SQL_TABLE_NAME} GROUP BY 1 ;;
  }
  dimension: group_by { primary_key: yes }
}
"""


class TestProject:
    def migrate(self, tmp_path, view, fields):
        (tmp_path / "repo").mkdir()
        (tmp_path / "repo" / "views.lkml").write_text(textwrap.dedent(LKML))
        (tmp_path / "scope.csv").write_text(
            "phase,view,field,type,omni_view,omni_field,owner,status,notes\n"
            + "".join(f"0,{view},{f},dimension,,,Team A,ready,\n" for f in fields))
        result = MigrationOrchestrator(
            skill_path=SKILL_ROOT, looker_repo=tmp_path / "repo", omni_repo=tmp_path / "out" / "views",
            csv_path=tmp_path / "scope.csv").migrate_view(view, 0, "Team A")
        assert result.success, result.error_message
        return load_yaml(result.view_file_path), result.report_file_path.read_text()

    def test_field(self, tmp_path):
        view, report = self.migrate(tmp_path, "stores", ["id", "group_by"])
        assert view["dimensions"]["group_by"]["sql"] == (
            f"CASE\n  WHEN {LEVEL} = 'country' THEN ${{country}}\n  WHEN {LEVEL} = 'city' THEN ${{city}}\nEND")
        # The branches are dependencies, and the parameter is shown because SQL uses it
        assert "auto_dependency" in view["dimensions"]["city"]["tags"]
        assert view["filters"]["level"]["type"] == "string" and "hidden" not in view["filters"]["level"]
        assert "every branch returns the same type" in report

    def test_branches_of_different_types_need_a_person(self, tmp_path):
        view, report = self.migrate(tmp_path, "stores", ["id", "group_by", "mixed"])
        assert "ELSE ${id}" in view["dimensions"]["mixed"]["sql"]
        assert "MANUAL ACTION REQUIRED" in report and "number: `${id}`" in report

    def test_derived_table(self, tmp_path):
        view, _ = self.migrate(tmp_path, "store_totals", ["group_by"])
        assert f"SELECT CASE WHEN {LEVEL} = 'country' THEN country ELSE city END AS group_by" in view["sql"]
        assert "FROM shop.stores GROUP BY 1" in view["sql"]
