"""
Fields that read a parameter or filter of their own view, in an explore that
joins the view under an alias. Omni fills a token from the name the view has
in the topic, so the topic writes these fields again with the alias. Each
test builds a small LookML project in tmp_path.
"""

import textwrap

from conftest import SKILL_ROOT, load_yaml
from lib.orchestrator import MigrationOrchestrator

VIEWS = """
view: sales {
  sql_table_name: shop.sales ;;
  dimension: id { primary_key: yes type: number sql: ${TABLE}.id ;; }
  dimension: store_key { type: number sql: ${TABLE}.store_key ;; }
  parameter: unit { type: unquoted allowed_value: { value: "net" } allowed_value: { value: "gross" } }
  dimension: unit_label { sql: {% if unit._parameter_value == 'net' %} 'Net' {% else %} 'Gross' {% endif %} ;; }
}
view: stores {
  sql_table_name: shop.stores ;;
  parameter: level { type: unquoted allowed_value: { value: "country" } allowed_value: { value: "city" } }
  filter: city_pick { type: string }
  dimension: id { primary_key: yes type: number sql: ${TABLE}.id ;; }
  dimension: country { sql: ${TABLE}.country ;; }
  dimension: city { sql: ${TABLE}.city ;; }
  dimension: area {
    label: "Area" description: "Country or city" hidden: yes
    required_access_grants: [can_see_area]
    sql: {% if level._parameter_value == 'country' %} ${country} {% else %} ${city} {% endif %} ;;
  }
  dimension: named { sql: {% if stores.level._parameter_value == 'country' %} 'c' {% else %} 't' {% endif %} ;; }
  dimension: area_upper { sql: UPPER(${area}) ;; }
  dimension: area_tier { type: tier tiers: [1] sql: {% parameter level %} ;; }
  measure: picked_stores {
    type: count_distinct
    sql: CASE WHEN {% condition city_pick %} ${city} {% endcondition %} THEN ${id} END ;;
    filters: [country: "PT"]
  }
}
view: store_totals {
  parameter: pick { type: unquoted default_value: "a" allowed_value: { value: "a" } }
  parameter: no_default { type: number }
  derived_table: { sql: SELECT {% if pick._parameter_value == 'a' %} city {% else %} country {% endif %} AS area
                        FROM shop.stores WHERE size > {% parameter no_default %} ;; }
  dimension: area { primary_key: yes }
}
view: big_stores { extends: [stores] dimension: size { type: number sql: ${TABLE}.size ;; } }
"""

MODEL = """
access_grant: can_see_area { user_attribute: team allowed_values: ["ops"] }
explore: sales {
  join: shop { from: stores relationship: many_to_one sql_on: ${sales.store_key} = ${shop.id} ;; }
  join: depot { from: big_stores relationship: many_to_one sql_on: ${sales.store_key} = ${depot.id} ;; }
}
explore: plain {
  from: sales
  view_name: sales
  join: stores { relationship: many_to_one sql_on: ${sales.store_key} = ${stores.id} ;; }
}
explore: branch { from: stores }
explore: totals { from: store_totals }
explore: store_totals {}
"""


def migrate(tmp_path, explore, model=MODEL, **kwargs):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "shop.view.lkml").write_text(textwrap.dedent(VIEWS))
    (repo / "shop.model.lkml").write_text(textwrap.dedent(model))
    result = MigrationOrchestrator(skill_path=SKILL_ROOT, looker_repo=repo,
                                   omni_repo=tmp_path / "out" / "topics").migrate_explore(explore, **kwargs)
    assert result.success, result.error_message
    return (load_yaml(tmp_path / "out" / "topics" / f"{explore}.topic.yaml"),
            (tmp_path / "out" / "reports" / f"{explore}_explore.md").read_text())


def test_fields_are_written_under_the_alias_with_its_name_in_the_token(tmp_path):
    topic, report = migrate(tmp_path, "sales")
    shop = topic["views"]["shop"]
    assert shop["extends"] == ["stores"]
    assert shop["dimensions"]["area"] == {
        "sql": "CASE WHEN {{ filters.shop.level.value }} = 'country' THEN ${country} ELSE ${city} END",
        "required_access_grants": ["can_see_area"]}
    # A view that names itself in the tag means the same thing
    assert "filters.shop.level.value" in shop["dimensions"]["named"]["sql"]
    # The whole measure is written: one with only `sql` loses its aggregate type and filters
    assert shop["measures"] == {"picked_stores": {
        "sql": "CASE WHEN {{# shop.city_pick.filter }} ${city} {{/ shop.city_pick.filter }} THEN ${id} END",
        "aggregate_type": "count_distinct", "filters": {"country": {"is": "PT"}}}}
    section = report.split("## Fields rewritten for an alias")[1].split("\n## ")[0]
    assert "- `shop` (view `stores`): `area`, `named`, `picked_stores`" in section


def test_inherited_fields_follow_the_alias_of_the_extending_view(tmp_path):
    topic, _ = migrate(tmp_path, "sales")
    assert "filters.depot.level.value" in topic["views"]["depot"]["dimensions"]["area"]["sql"]
    assert "depot.city_pick.filter" in topic["views"]["depot"]["measures"]["picked_stores"]["sql"]


def test_base_view_alias(tmp_path):
    topic, _ = migrate(tmp_path, "branch")
    assert "filters.branch.level.value" in topic["views"]["branch"]["dimensions"]["area"]["sql"]


def test_a_view_under_its_own_name_needs_nothing(tmp_path):
    topic, report = migrate(tmp_path, "plain")
    assert "dimensions" not in topic.get("views", {}).get("stores", {})
    assert "Fields rewritten for an alias" not in report


def test_a_field_that_does_not_convert_is_not_added(tmp_path):
    topic, _ = migrate(tmp_path, "sales")
    assert "area_tier" not in topic["views"]["shop"]["dimensions"]
    assert "area_upper" not in topic["views"]["shop"]["dimensions"]  # it reads `${area}`, rewritten above


def test_an_alias_the_topic_does_not_declare_is_reported(tmp_path):
    # With --relationships-file the alias comes from `join_to_view_as`, and the topic has no block to write in
    topic, report = migrate(tmp_path, "sales", relationships_file=True)
    assert "dimensions" not in topic.get("views", {}).get("shop", {})
    item = report.split("### Parameters that do not reach an alias")[1].split("\n#")[0]
    assert "- `shop` (view `stores`): area, named, picked_stores" in item
    assert "Fields rewritten for an alias" not in report


def test_a_default_value_lost_in_an_aliased_derived_table_is_reported(tmp_path):
    _, report = migrate(tmp_path, "totals")
    item = report.split("### Default values that do not reach a derived table")[1].split("\n#")[0]
    assert "- `totals` (view `store_totals`): `totals.pick` (default `a`)" in item
    assert "no_default" not in item


def test_a_default_value_under_the_real_name_is_not_reported(tmp_path):
    _, report = migrate(tmp_path, "store_totals")
    assert "Default values that do not reach" not in report
