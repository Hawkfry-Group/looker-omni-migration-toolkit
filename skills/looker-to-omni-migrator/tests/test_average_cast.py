"""
`average_cast_type`: the cast that keeps the decimals of an average of whole
numbers on warehouses where an integer divided by an integer is an integer.
"""

import textwrap

import pytest

from conftest import SKILL_ROOT, load_yaml
from lib.config import MigrationConfig
from lib.orchestrator import MigrationOrchestrator
from lib.rule_applier import RuleApplier

LKML = """
view: orders {
  sql_table_name: shop.orders ;;
  dimension: id { primary_key: yes type: number sql: ${TABLE}.id ;; }
  dimension: items { type: number sql: ${TABLE}.items ;; }
  measure: average_items { type: average sql: ${items} ;; filters: [id: ">5"] value_format_name: decimal_2 }
  measure: total_items { type: sum sql: ${items} ;; }
  measure: median_items { type: median sql: ${items} ;; }
  measure: ratio { type: number sql: AVG(${items}) ;; }
}
"""


def config_file(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return path


def migrate(tmp_path, config=None):
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "orders.view.lkml").write_text(textwrap.dedent(LKML))
    (tmp_path / "scope.csv").write_text("phase,view,field,type,omni_view,omni_field,owner,status,notes\n" + "".join(
        f"0,orders,{name},{kind},,,Team A,ready,\n" for name, kind in (
            ("id", "dimension"), ("items", "dimension"), ("average_items", "measure"), ("total_items", "measure"),
            ("median_items", "measure"), ("ratio", "measure"))))
    result = MigrationOrchestrator(skill_path=SKILL_ROOT, looker_repo=tmp_path / "repo",
                                   omni_repo=tmp_path / "out" / "views", csv_path=tmp_path / "scope.csv",
                                   config=config).migrate_view("orders", 0, "Team A")
    assert result.success, result.error_message
    return load_yaml(result.view_file_path)["measures"], result.report_file_path.read_text()


def test_off_by_default_and_named_in_the_report(tmp_path):
    measures, report = migrate(tmp_path)
    assert measures["average_items"]["sql"] == "${items}"
    assert "Average measures written without a cast: average_items." in report and "average_cast_type" in report


def test_only_average_measures_are_cast(tmp_path):
    measures, report = migrate(tmp_path, MigrationConfig.load(
        config_file(tmp_path, "average_cast_type: DOUBLE PRECISION\n")))
    average = measures["average_items"]
    assert average["sql"] == "CAST(${items} AS DOUBLE PRECISION)"
    assert average["aggregate_type"] == "average" and average["filters"] and average["format"]
    assert measures["total_items"]["sql"] == measures["median_items"]["sql"] == "${items}"
    assert measures["ratio"]["sql"] == "AVG(${items})"  # written by hand in Looker, which does not cast it either
    assert "without a cast" not in report and "Average cast to DOUBLE PRECISION" in report


def test_the_field_is_still_a_dependency():
    result = RuleApplier(phase=0, average_cast_type="FLOAT64").convert_measure(
        "average_items", {"type": "average", "sql": "${items}"}, {"items"}, set())
    assert result.omni_field.sql == "CAST(${items} AS FLOAT64)" and result.dependencies == {"items"}


@pytest.mark.parametrize("value, expected", [
    ("", None), ("~", None), ("FLOAT64", "FLOAT64"), ("DECIMAL(18, 4)", "DECIMAL(18, 4)")])
def test_accepted_values(tmp_path, value, expected):
    assert MigrationConfig.load(config_file(tmp_path, f"average_cast_type: {value}\n")).average_cast_type == expected


@pytest.mark.parametrize("value", ["'FLOAT) + (1'", "'FLOAT; DROP'", "[FLOAT]", "'1'"])
def test_anything_but_a_type_name_is_refused(tmp_path, value):
    with pytest.raises(ValueError, match="average_cast_type must be a SQL type"):
        MigrationConfig.load(config_file(tmp_path, f"average_cast_type: {value}\n"))
