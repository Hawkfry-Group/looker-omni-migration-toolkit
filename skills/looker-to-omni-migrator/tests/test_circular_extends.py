"""
Views that extend each other: a main view and the add-on view that holds its
custom fields, where the add-on names the main view back. Looker skips the
link that closes the loop and keeps everything else. Omni reports a circular
view extension, so that one link is left out of the files. Each test builds a
small LookML project in tmp_path.
"""

import textwrap

import pytest

from conftest import SKILL_ROOT, load_yaml
from lib.looker_parser import effective_view, extends_loop, load_views, loop_closing_parents, resolve_view_extends
from lib.orchestrator import MigrationOrchestrator

CSV_HEADER = "phase,view,field,type,omni_view,omni_field,owner,status,notes\n"

LOOP = """
view: shared_fields {
  dimension: id { primary_key: yes type: number sql: ${TABLE}.id ;; }
  dimension: status { type: string sql: ${TABLE}.status ;; }
}
view: orders {
  extends: [shared_fields, orders_custom]
  sql_table_name: shop.orders ;;
  dimension: amount { type: number sql: ${TABLE}.amount ;; }
  parameter: unit { type: unquoted allowed_value: { value: "net" } allowed_value: { value: "gross" } }
  measure: count { type: count }
}
view: orders_custom {
  extends: [orders]
  dimension: is_large { type: yesno sql: ${amount} > 100 ;; }
  dimension: status_label { sql: UPPER(${status}) ;; }
  dimension: unit_label { sql: '{% parameter unit %}' ;; }
  dimension: broken { sql: ${no_such_field} ;; }
  measure: large_amount { type: sum sql: ${amount} ;; filters: [is_large: "yes"] }
}
"""

EXPLORE = "explore: orders {}\n"


def make_repo(tmp_path, lkml, explores=EXPLORE):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "views.lkml").write_text(textwrap.dedent(lkml))
    (repo / "shop.model.lkml").write_text(textwrap.dedent(explores))
    return repo


def orchestrator(tmp_path, repo, rows=()):
    scope = tmp_path / "scope.csv"
    scope.write_text(CSV_HEADER + "".join(f"0,{v},{f},{t},,,Team A,ready,\n" for v, f, t in rows or [("x", "y", "z")]))
    return MigrationOrchestrator(skill_path=SKILL_ROOT, looker_repo=repo, omni_repo=tmp_path / "out" / "views",
                                 csv_path=scope)


def migrate(tmp_path, repo, view, rows):
    result = orchestrator(tmp_path, repo, rows).migrate_view(view, 0, "Team A")
    assert result.success, result.error_message
    return (load_yaml(tmp_path / "out" / "views" / f"{view}.view.yaml"),
            (tmp_path / "out" / "reports" / f"{view}.migration.md").read_text(), result)


class TestResolution:
    def resolve(self, tmp_path, lkml, *names):
        definitions, _ = load_views(str(make_repo(tmp_path, lkml)))
        cache = {}
        return [resolve_view_extends(definitions[name][0], definitions, cache) for name in names], definitions

    def test_only_the_link_back_is_skipped(self, tmp_path):
        (orders, custom), definitions = self.resolve(tmp_path, LOOP, "orders", "orders_custom")
        assert orders.problem is None and custom.problem is None
        assert {"id", "status", "is_large", "status_label", "large_amount"} <= set(orders.fields)
        assert {"id", "status", "amount", "count", "unit"} <= set(custom.fields)
        full = effective_view(definitions["orders"][0], orders, include_inherited=True)
        assert {"id", "status", "amount", "is_large"} <= set(full.dimensions)
        assert custom.source.sql_table_name == "shop.orders"

    @pytest.mark.parametrize("order", [("orders", "orders_custom"), ("orders_custom", "orders")])
    def test_the_result_does_not_depend_on_which_view_is_resolved_first(self, tmp_path, order):
        resolutions, _ = self.resolve(tmp_path, LOOP, *order)
        by_name = {r.view_name: r for r in resolutions}
        assert "is_large" in by_name["orders"].fields and "amount" not in by_name["orders"].fields
        assert "amount" in by_name["orders_custom"].fields and "is_large" not in by_name["orders_custom"].fields

    def test_the_main_view_wins_over_its_add_on(self, tmp_path):
        (orders, _), definitions = self.resolve(tmp_path, """
            view: orders { extends: [orders_custom] sql_table_name: shop.orders ;; dimension: tier { sql: ${TABLE}.tier ;; } }
            view: orders_custom { extends: [orders] dimension: tier { label: "Custom" sql: 'x' ;; } }
        """, "orders", "orders_custom")
        tier = effective_view(definitions["orders"][0], orders).dimensions["tier"]
        assert tier["sql"] == "${TABLE}.tier" and tier["label"] == "Custom"

    def test_loop_of_three_and_a_view_that_extends_itself(self, tmp_path):
        (a, c, own), definitions = self.resolve(tmp_path, """
            view: a { extends: [b] sql_table_name: shop.a ;; dimension: fa {} }
            view: b { extends: [c] dimension: fb {} }
            view: c { extends: [a] dimension: fc {} }
            view: own { extends: [own] dimension: fo {} }
        """, "a", "c", "own")
        assert set(a.fields) == {"fb", "fc"} and set(c.fields) == {"fa", "fb"}
        assert own.problem is None and own.fields == {}
        assert extends_loop("a", definitions) == {"a", "b", "c"}
        assert extends_loop("own", definitions) == {"own"}

    def test_one_link_of_each_loop_is_left_out(self, tmp_path):
        _, definitions = self.resolve(tmp_path, """
            view: a { extends: [b, d] sql_table_name: shop.a ;; }
            view: b { extends: [c] }
            view: c { extends: [a] }
            view: d { extends: [a] }
            view: outside { extends: [c] }
        """)
        closing = loop_closing_parents(definitions, rank=lambda name: (not definitions[name][0].sql_table_name, name))
        assert closing == {"c": ["a"], "d": ["a"]}


class TestMigration:
    def test_main_view_keeps_its_links_and_every_field(self, tmp_path):
        repo = make_repo(tmp_path, LOOP)
        view, _, result = migrate(tmp_path, repo, "orders", [("orders", "amount", "dimension"),
                                                             ("orders", "count", "measure")])
        assert view["extends"] == ["shared_fields", "orders_custom"]
        assert not any("not included" in issue or "No primary key" in issue for issue in result.issues)
        # Liquid that names the view itself is written with the main view's own token
        assert view["dimensions"]["unit_label"]["sql"] == "{{ filters.orders.unit.value }}"

    def test_add_on_view_becomes_a_template_without_the_link_back(self, tmp_path):
        repo = make_repo(tmp_path, LOOP)
        view, report, result = migrate(tmp_path, repo, "orders_custom", [
            ("orders_custom", "is_large", "dimension"), ("orders_custom", "large_amount", "measure"),
            ("orders_custom", "broken", "dimension")])
        assert view["template"] is True
        assert "extends" not in view and "table_name" not in view
        # Fields of the main view are accepted as references, not copied
        assert view["dimensions"]["is_large"]["sql"] == "${amount} > 100"
        assert view["measures"]["large_amount"]["filters"] == {"is_large": {"is": True}}
        assert "amount" not in view["dimensions"] and "id" not in view["dimensions"]
        # A field neither view has is still refused
        assert "broken" not in view["dimensions"]
        assert any("no_such_field" in issue for issue in result.issues)
        assert "Circular extends" in report and "The link to `orders` is not written" in report

    def test_add_on_view_used_by_an_explore_is_complete(self, tmp_path):
        repo = make_repo(tmp_path, LOOP, "explore: orders {}\nexplore: orders_custom {}\n")
        view, report, _ = migrate(tmp_path, repo, "orders_custom", [("orders_custom", "is_large", "dimension"),
                                                                    ("orders", "amount", "dimension")])
        assert "template" not in view and "extends" not in view
        assert view["table_name"] == "orders" and view["schema"] == "shop"
        assert {"id", "status", "amount", "is_large"} <= set(view["dimensions"])
        assert view["dimensions"]["id"]["primary_key"] is True
        assert "unit" in view["filters"]
        assert view["dimensions"]["unit_label"]["sql"] == "{{ filters.orders_custom.unit.value }}"
        # Copied fields keep the visibility the CSV gives them in the main view
        assert "hidden" not in view["dimensions"]["amount"] and view["dimensions"]["status"]["hidden"] is True
        assert "resolved_from_extends" in view["dimensions"]["amount"]["tags"]
        assert "were written into this view" in report

    def test_view_outside_the_loop_gets_what_the_template_does_not_bring(self, tmp_path):
        repo = make_repo(tmp_path, LOOP + """
            view: returns { extends: [orders_custom] sql_table_name: shop.returns ;; dimension: reason {} }
        """, "explore: orders {}\nexplore: returns {}\n")
        view, _, _ = migrate(tmp_path, repo, "returns", [("returns", "reason", "dimension")])
        assert view["extends"] == ["orders_custom"]
        assert {"reason", "amount", "id", "status"} <= set(view["dimensions"])
        assert "is_large" not in view["dimensions"]

    def test_field_of_the_main_view_that_is_not_migrated_stops_the_add_on_field(self, tmp_path):
        repo = make_repo(tmp_path, """
            view: orders {
              extends: [orders_custom]
              sql_table_name: shop.orders ;;
              dimension: band { type: tier tiers: [0, 10] sql: ${TABLE}.amount ;; }
            }
            view: orders_custom { extends: [orders] dimension: band_label { sql: ${band} ;; } dimension: ok {} }
        """)
        view, _, result = migrate(tmp_path, repo, "orders_custom", [("orders_custom", "band_label", "dimension"),
                                                                    ("orders_custom", "ok", "dimension")])
        assert "band_label" not in view["dimensions"] and "ok" in view["dimensions"]
        assert any("band_label" in issue and "from view orders" in issue for issue in result.issues)

    def test_parent_that_resolves_a_field_differently_on_its_own(self, tmp_path):
        # On its own `mix` reaches `extra` through `orders` first, so `addon` wins there. From `orders` it does not
        repo = make_repo(tmp_path, """
            view: orders { extends: [mix, extra] sql_table_name: shop.orders ;; dimension: id {} }
            view: mix { extends: [addon, extra] }
            view: addon { extends: [orders] dimension: tier { sql: 'addon' ;; } }
            view: extra { dimension: tier { sql: 'extra' ;; } dimension: same { sql: 'same' ;; } }
        """)
        mix, _, _ = migrate(tmp_path, repo, "mix", [("mix", "tier", "dimension")])
        view, _, _ = migrate(tmp_path, repo, "orders", [("orders", "id", "dimension")])
        assert view["extends"] == ["mix", "extra"]
        assert mix["dimensions"]["tier"]["sql"] == "'addon'" and view["dimensions"]["tier"]["sql"] == "'extra'"
        assert "same" not in view["dimensions"]  # the parents bring this one as it is

    def test_parameter_that_both_sides_of_a_loop_also_get_from_a_shared_parent(self, tmp_path):
        repo = make_repo(tmp_path, """
            view: picks { parameter: pick { type: unquoted allowed_value: { value: "a" } } }
            view: orders { extends: [orders_custom, picks] sql_table_name: shop.orders ;;
              dimension: id { primary_key: yes } dimension: picked { sql: '{% parameter pick %}' ;; } }
            view: orders_custom { extends: [orders, picks] }
        """)
        view, _, _ = migrate(tmp_path, repo, "orders", [("orders", "picked", "dimension")])
        assert view["dimensions"]["picked"]["sql"] == "{{ filters.orders.pick.value }}"
        picks, _, _ = migrate(tmp_path, repo, "picks", [("picks", "pick", "filter")])
        assert picks["filters"]["pick"]["type"] == "string"

    def test_parameter_a_template_only_gets_through_the_loop_comes_from_the_other_parent(self, tmp_path):
        repo = make_repo(tmp_path, """
            view: left { parameter: pick { type: unquoted allowed_value: { value: "a" } } }
            view: right { parameter: pick { type: unquoted allowed_value: { value: "b" } } }
            view: middle { extends: [left, right] }
            view: orders { extends: [orders_custom, middle] sql_table_name: shop.orders ;; dimension: id {} }
            view: orders_custom { extends: [orders] dimension: picked { sql: ${TABLE}.{% parameter pick %} ;; } }
        """)
        middle, _, _ = migrate(tmp_path, repo, "middle", [("orders_custom", "picked", "dimension")])
        assert middle["filters"]["pick"]["type"] == "column" and "hidden" not in middle["filters"]["pick"]

    def test_use_in_a_template_counts_for_the_view_that_settles_the_parameter(self, tmp_path):
        repo = make_repo(tmp_path, """
            view: left { parameter: pick { type: unquoted allowed_value: { value: "a" } } }
            view: right {
              parameter: pick { type: unquoted allowed_value: { value: "b" } }
              derived_table: { sql: SELECT '{% parameter pick %}' AS id ;; }
              dimension: id { primary_key: yes }
            }
            view: orders { extends: [orders_custom, left, right] sql_table_name: shop.orders ;; }
            view: orders_custom { extends: [orders] dimension: picked { sql: ${TABLE}.{% parameter pick %} ;; } }
        """)
        rows = [("orders_custom", "picked", "dimension"), ("right", "id", "dimension")]
        orders, _, _ = migrate(tmp_path, repo, "orders", rows)
        assert orders["filters"]["pick"]["type"] == "column" and "picked" in orders["dimensions"]
        custom, _, _ = migrate(tmp_path, repo, "orders_custom", rows)
        assert "picked" in custom["dimensions"]
        assert orchestrator(tmp_path, repo, rows).migrate_view("right", 0, "Team A").success

    @pytest.mark.parametrize("listed, hidden", [("orders", False), ("right", True)])
    def test_copied_field_has_the_visibility_of_the_view_that_settles_it(self, tmp_path, listed, hidden):
        repo = make_repo(tmp_path, """
            view: left { dimension: tier { sql: 'left' ;; } }
            view: right { dimension: tier { sql: 'right' ;; } }
            view: orders { extends: [orders_custom, left, right] sql_table_name: shop.orders ;; }
            view: orders_custom { extends: [orders] dimension: own {} }
        """, "explore: orders_custom {}\n")
        view, _, _ = migrate(tmp_path, repo, "orders_custom", [(listed, "tier", "dimension"),
                                                               ("orders_custom", "own", "dimension")])
        assert view["dimensions"]["tier"]["sql"] == "'right'"
        assert view["dimensions"]["tier"].get("hidden", False) is hidden

    @pytest.mark.parametrize("listed, hidden", [("orders", False), ("orders_custom", True)])  # the template has no `id`
    def test_field_copied_through_a_template_keeps_the_visibility_of_the_main_view(self, tmp_path, listed, hidden):
        repo = make_repo(tmp_path, """
            view: orders { extends: [orders_custom] sql_table_name: shop.orders ;; dimension: id { primary_key: yes } }
            view: orders_custom { extends: [orders] dimension: own {} }
            view: returns { extends: [orders_custom] sql_table_name: shop.returns ;; dimension: reason {} }
        """, "explore: returns {}\n")
        view, _, _ = migrate(tmp_path, repo, "returns", [(listed, "id", "dimension"), ("returns", "reason", "dimension")])
        assert view["dimensions"]["id"].get("hidden", False) is hidden
