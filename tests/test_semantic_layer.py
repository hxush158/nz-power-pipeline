# tests/test_semantic_layer.py
# 语义层（semantic/nz_power_metrics.yaml）与 dbt 模型（dbt/models/marts/_marts.yml）的一致性检查。
# 每个 check_* 函数返回问题列表；空列表表示通过。
# 每条用例都有两个测试：真实文件应通过；故意改错的副本应报出对应问题。
import copy
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SEMANTIC_PATH = ROOT / "semantic" / "nz_power_metrics.yaml"
MARTS_PATH = ROOT / "dbt" / "models" / "marts" / "_marts.yml"


def _load(path):
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def _dbt_columns(marts):
    """{模型名: {列名, ...}}"""
    return {m["name"]: {c["name"] for c in m.get("columns", [])} for m in marts["models"]}


def check_columns_exist(semantic, marts):
    """用例 a：每个指标的 view.column 都能在 _marts.yml 里找到。"""
    dbt = _dbt_columns(marts)
    problems = []
    for m in semantic["metrics"]:
        view, col = m["view"], m["column"]
        if view not in dbt:
            problems.append(f"{m['en']}: 视图 {view} 不在 dbt 项目里")
        elif col not in dbt[view]:
            problems.append(f"{m['en']}: 列 {view}.{col} 不在 dbt 项目里")
    return problems


def check_views_are_marts(semantic, marts):
    """用例 b：views 里只能是 mart_* 或 v_* 视图（不含 fact_/dim_），且都存在于 dbt 项目。
    指标引用的视图也必须在 views 中声明。"""
    dbt = _dbt_columns(marts)
    declared = [v["view"] for v in semantic["views"]]
    problems = []
    for v in declared:
        if v.startswith(("fact_", "dim_")):
            problems.append(f"{v}: 不允许把事实表或维度表暴露给模型")
        if v not in dbt:
            problems.append(f"{v}: 不在 dbt 项目里")
    for m in semantic["metrics"]:
        if m["view"] not in declared:
            problems.append(f"{m['en']}: 引用了未在 views 中声明的视图 {m['view']}")
    return problems


def check_metric_fields(semantic, marts):
    """用例 c：definition 非空、unit 字段存在、en 不重复。
    unit 允许为空字符串（如价格版本），但字段必须写出来，避免漏填。"""
    problems = []
    seen = set()
    for m in semantic["metrics"]:
        en = m.get("en")
        if not en:
            problems.append("有指标缺少 en")
            continue
        if en in seen:
            problems.append(f"{en}: en 重复")
        seen.add(en)
        if not str(m.get("definition", "")).strip():
            problems.append(f"{en}: definition 为空")
        if "unit" not in m:
            problems.append(f"{en}: 缺少 unit 字段")
    return problems


@pytest.fixture(scope="module")
def semantic():
    return _load(SEMANTIC_PATH)


@pytest.fixture(scope="module")
def marts():
    return _load(MARTS_PATH)


def _metric(sem, en):
    return next(m for m in sem["metrics"] if m["en"] == en)


def _conv(sem, key):
    """A convention's full text: the user text plus its query rule, if any (2026-12.1 split)."""
    return sem["conventions"][key] + " " + sem.get("query_rules", {}).get(key, "")


def _notes(m):
    """A metric's notes for both readers (notes + query_notes)."""
    return " ".join(m.get("notes", []) + m.get("query_notes", []))


# ---- 用例 a ----
def test_a_columns_exist(semantic, marts):
    assert check_columns_exist(semantic, marts) == []


def test_a_misspelled_column_is_reported(semantic, marts):
    bad = copy.deepcopy(semantic)
    _metric(bad, "avg_price")["column"] = "avg_priec"
    problems = check_columns_exist(bad, marts)
    assert len(problems) == 1
    assert "avg_priec" in problems[0]


# ---- 用例 b ----
def test_b_views_are_marts(semantic, marts):
    assert check_views_are_marts(semantic, marts) == []


def test_b_fact_table_is_rejected(semantic, marts):
    bad = copy.deepcopy(semantic)
    bad["views"].append({"view": "fact_electricity_price", "grain": "x", "description": "x", "keys": []})
    problems = check_views_are_marts(bad, marts)
    assert any("fact_electricity_price" in p for p in problems)


def test_b_undeclared_view_is_reported(semantic, marts):
    bad = copy.deepcopy(semantic)
    bad["views"] = [v for v in bad["views"] if v["view"] != "mart_daily_price"]
    problems = check_views_are_marts(bad, marts)
    assert any("mart_daily_price" in p for p in problems)


# ---- 用例 c ----
def test_c_metric_fields(semantic, marts):
    assert check_metric_fields(semantic, marts) == []


def test_c_empty_definition_is_reported(semantic, marts):
    bad = copy.deepcopy(semantic)
    _metric(bad, "min_price")["definition"] = "  "
    problems = check_metric_fields(bad, marts)
    assert problems == ["min_price: definition 为空"]


def test_c_duplicate_en_is_reported(semantic, marts):
    bad = copy.deepcopy(semantic)
    bad["metrics"][1]["en"] = bad["metrics"][0]["en"]
    problems = check_metric_fields(bad, marts)
    assert any("en 重复" in p for p in problems)


# ---- 用例 d–g：发电数据进入语义层（2026-11-09）----
FUELS = ["Hydro", "Wind", "Geothermal", "Solar", "Gas", "Coal", "Diesel", "Wood", "Battery storage"]


def test_d_generation_views_and_metrics_are_declared(semantic):
    views = {v["view"]: v for v in semantic["views"]}
    assert views["mart_daily_generation"]["keys"] == ["trading_date", "island", "zone", "fuel"]
    assert views["mart_daily_generation_weighted_price"]["keys"] == ["trading_date", "island", "fuel"]
    pairs = {(m["view"], m["column"]) for m in semantic["metrics"]}
    assert ("mart_daily_generation", "generation_kwh") in pairs
    assert ("mart_daily_generation", "plant_count") in pairs
    assert ("mart_daily_generation_weighted_price", "generation_kwh") in pairs
    assert ("mart_daily_generation_weighted_price", "interim_generation_kwh") in pairs
    assert ("mart_daily_generation_weighted_price", "weighted_avg_price") in pairs


def test_e_not_available_no_longer_claims_missing_generation_but_keeps_demand(semantic):
    text = _conv(semantic, "not_available").lower()
    assert "no volume, demand or generation data" not in text
    assert "demand" in text  # 没有需求量数据这一点仍然要说清楚


def test_f_weighted_price_says_it_is_not_a_demand_side_price(semantic):
    m = _metric(semantic, "weighted_avg_price")
    text = (m["definition"] + " " + _notes(m)).lower()
    assert "demand" in text and "not" in text
    assert m["unit"] == "NZD/MWh"


def test_g_fuel_convention_lists_every_fuel(semantic):
    text = _conv(semantic, "fuel")
    for fuel in FUELS:
        assert fuel in text


def test_h_metric_names_are_unique_across_the_new_views(semantic, marts):
    # en 不能重复（用例 c），两个视图都有 generation_kwh 列，所以第二个指标要用不同的 en
    assert check_metric_fields(semantic, marts) == []
    assert check_columns_exist(semantic, marts) == []


# ---- 用例 i–m：跨节点平均的口径（2026-11-10）----
NODE_REFERENCE_PATH = ROOT / "dbt" / "seeds" / "node_reference.csv"


def test_i_avg_price_no_longer_says_cross_node_average_is_meaningless(semantic):
    m = _metric(semantic, "avg_price")
    text = _notes(m).lower()
    assert "no clear business meaning" not in text      # 与 not_available 里"可以按岛分组"自相矛盾
    assert "unweighted" in text
    assert "cross_node_average" in text


def test_j_cross_node_average_convention_requires_the_caveats(semantic):
    text = _conv(semantic, "cross_node_average").lower()
    assert "unweighted" in text                           # 必须说明不加权
    assert "number of nodes" in text                      # 必须给出参与的节点数
    assert "market price" in text and "never" in text     # 不能说成市场价


def test_k_reference_nodes_convention_and_nodes_exist_with_expected_islands(semantic):
    import csv

    text = _conv(semantic, "reference_nodes")
    assert "OTA2201" in text and "BEN2201" in text
    assert "no single national price" in text.lower()
    with NODE_REFERENCE_PATH.open(encoding="utf-8") as f:
        islands = {r["node_id"]: r["island"] for r in csv.DictReader(f)}
    assert islands["OTA2201"] == "NI"
    assert islands["BEN2201"] == "SI"


def test_l_not_available_points_to_cross_node_average(semantic):
    assert "cross_node_average" in _conv(semantic, "not_available")


def test_m_version_is_bumped_for_the_new_conventions(semantic):
    assert semantic["version"] == "2026-12.1"


def test_n_cross_node_average_is_pooled_over_current_price_rows(semantic):
    """Decision 2026-11-10: average the mart_current_price rows directly (pooled),
    not an average of per-node daily averages."""
    text = _conv(semantic, "cross_node_average").lower()
    assert "mart_current_price" in text
    assert "every node counts equally" not in text
    assert "do not average" in text and "daily averages" in text
    assert "fewer rows" in text
    assert "date range" in text


def test_o_cross_node_average_carries_the_worked_example(semantic):
    """North Island, 2026-04-08: WHU1101 first appears with 27 of 48 periods."""
    text = _conv(semantic, "cross_node_average")
    for token in ("2026-04-08", "WHU1101", "162 nodes", "7,755", "162.08"):
        assert token in text, token


def test_p_fuel_convention_says_battery_storage_is_not_a_fuel(semantic):
    """Decision 2026-11-14: Battery storage is storage, excluded from totals, shares and fuel rankings."""
    text = _conv(semantic, "fuel").lower()
    assert "battery storage" in text and "not a fuel" in text
    for word in ("total generation", "share", "ranking", "unless", "say"):
        assert word in text, word


def test_q_generation_kwh_pitfall_excludes_battery_from_totals(semantic):
    text = _notes(_metric(semantic, "generation_kwh")).lower()
    assert "battery storage" in text
    assert "exclude" in text and "total generation" in text
    assert "counted twice" in text  # the reason: energy was already counted when the battery charged


def test_r_weighted_avg_price_pitfall_leaves_battery_out_of_fuel_rankings(semantic):
    text = _notes(_metric(semantic, "weighted_avg_price")).lower()
    assert "battery storage" in text and "not a fuel" in text
    assert "ranking" in text and "separately" in text


def _all_strings(node, skip_key=None):
    """Yield every string in the YAML tree except values under the key `en`."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k != "en":
                yield from _all_strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _all_strings(v)
    elif isinstance(node, str):
        yield node


def test_s_metric_names_that_are_not_column_names_always_carry_the_real_column(semantic):
    """2026-11-15: the model read priced_generation_kwh as a column name (Binder Error).
    Wherever a metric whose en differs from its column is mentioned, the real column and view must follow."""
    problems = []
    for m in semantic["metrics"]:
        if m["en"] == m["column"]:
            continue
        hint = f"column {m['column']} in {m['view']}"
        for text in _all_strings(semantic):
            start = 0
            while (i := text.find(m["en"], start)) != -1:
                if hint not in text[i : i + len(m["en"]) + 80]:
                    problems.append(text[max(0, i - 30) : i + 60])
                start = i + 1
    assert problems == [], problems


def test_t_node_count_metric_counts_distinct_node_ids_in_v_dim_node(semantic):
    """2026-11-15: the Router refused node-count questions because no metric covered them."""
    m = _metric(semantic, "node_count")
    assert m["view"] == "v_dim_node" and m["column"] == "node_id"
    assert m["aggregation"] == "count_distinct"
    assert "how many nodes" in [a.lower() for a in m["aliases"]]


def test_u_node_count_pitfalls_cover_dates_and_null_groups(semantic):
    text = _notes(_metric(semantic, "node_count"))
    assert "first_seen_date" in text and "on a given date" in text.lower()
    assert "19 nodes" in text and "KAW2201" in text  # region NULL: 18 transmission nodes + KAW2201
    assert "Waikato (WEL Networks)" in text  # region values carry the network name in brackets


def test_v_no_pitfall_or_convention_suggests_fuzzy_matching(semantic):
    """2026-11-17: ChemQ's catalog and text2sql rule 14 allow only exact listed values (no LIKE),
    so the dictionary must map names to the full listed value instead of suggesting a pattern."""
    for text in _all_strings(semantic):
        low = text.lower()
        assert "pattern" not in low and " like " not in low and "fuzzy" not in low, text
    text = _notes(_metric(semantic, "node_count"))
    assert "exact" in text.lower() and "Waikato (WEL Networks)" in text


def test_w_not_available_counts_kaw2201_among_region_null_nodes(semantic):
    """2026-11-17 golden review (N034): region is NULL for 19 nodes, not 18; KAW2201 lacks both zone and region."""
    text = _conv(semantic, "not_available")
    assert "19 nodes" in text and "KAW2201" in text
    assert "18 transmission-grid nodes" in text
    assert "NULL for the 18 transmission-grid nodes," not in text  # the old, incomplete sentence


# ---- 用例 x–z：给用户看的文字和给模型写 SQL 的文字分开（2026-12-07，ChemQ 请求）----
# ChemQ 回答定义题时把字典当引用来源，回答里出现了表名、列名和“不要直接查某表”这类写查询用的指示。
# 给用户的：conventions、指标的 definition 和 notes；给 SQL 生成的：query_rules、views、指标的 view/column/aggregation/query_notes。


def _user_texts(sem):
    """(位置, 文字)：所有给用户看、可以被引用的文字。"""
    for key, text in sem["conventions"].items():
        yield f"conventions.{key}", text
    for m in sem["metrics"]:
        yield f"{m['en']}.definition", m["definition"]
        for i, t in enumerate(m.get("notes", [])):
            yield f"{m['en']}.notes[{i}]", t


def check_user_text_has_no_schema_names(sem):
    """用例 z（ChemQ 要求的机械检查）：用户字段里不能出现 views 里的视图名、fact_/dim_ 开头的表名、任何 column 的值。"""
    names = {v["view"] for v in sem["views"]} | {m["column"] for m in sem["metrics"]}
    pattern = re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, names), key=len, reverse=True))
                         + r"|(?:fact|dim)_[a-z0-9_]+)\b")
    problems = []
    for where, text in _user_texts(sem):
        for hit in pattern.finditer(text):
            problems.append(f"{where}: '{hit.group(0)}'")
    return problems


USER_TEXT_FORBIDDEN = [
    (re.compile(r"\b[a-z0-9]+(?:_[a-z0-9]+)+\b"), "下划线命名的标识符"),
    (re.compile(r"\bNULL\b"), "NULL"),
    # 只认 SQL 特有的写法；普通英文里的 where、join 不算（“the final price where it exists”）
    (re.compile(r"count\(|group by|\b(?:SELECT|WHERE|JOIN|FROM)\b"), "SQL 写法"),
]


def check_user_text_is_plain(sem):
    """用例 y（比 z 更严）：也不许指标英文名、约定键名等任何下划线标识符、NULL 和 SQL 写法。"""
    problems = []
    for where, text in _user_texts(sem):
        for pattern, label in USER_TEXT_FORBIDDEN:
            hit = pattern.search(text)
            if hit:
                problems.append(f"{where}: {label} '{hit.group(0)}'")
    return problems


def check_two_audiences(sem):
    """用例 x：conventions 的值是纯文本；query_rules 的键都是已有约定；每个指标有 notes 和 query_notes，不再有 pitfalls。"""
    problems = []
    for key, text in sem["conventions"].items():
        if not isinstance(text, str) or not text.strip():
            problems.append(f"conventions.{key}: 应为非空文本")
    for key in sem.get("query_rules", {}):
        if key not in sem["conventions"]:
            problems.append(f"query_rules.{key}: 没有对应的约定")
    for m in sem["metrics"]:
        if "pitfalls" in m:
            problems.append(f"{m['en']}: 仍有 pitfalls，应拆成 notes 和 query_notes")
        for field in ("notes", "query_notes"):
            if not isinstance(m.get(field), list):
                problems.append(f"{m['en']}: 缺少 {field}")
    return problems


def test_x_every_entry_is_split_into_two_audiences(semantic):
    assert check_two_audiences(semantic) == []


def test_x_old_pitfalls_field_is_reported(semantic):
    bad = copy.deepcopy(semantic)
    m = _metric(bad, "min_price")
    m["pitfalls"] = m.pop("notes")
    problems = check_two_audiences(bad)
    assert any("min_price: 仍有 pitfalls" in p for p in problems)
    assert any("min_price: 缺少 notes" in p for p in problems)


def test_y_user_text_has_no_identifiers_or_sql(semantic):
    assert check_user_text_is_plain(semantic) == []


def test_y_identifier_in_user_text_is_reported(semantic):
    bad = copy.deepcopy(semantic)
    _metric(bad, "avg_price")["notes"].append("Average mart_current_price directly.")
    bad["conventions"]["trading_day"] += " Use count(distinct node_id)."
    problems = check_user_text_is_plain(bad)
    assert any("avg_price.notes" in p and "mart_current_price" in p for p in problems)
    assert any("conventions.trading_day" in p for p in problems)


def test_y_every_metric_keeps_something_for_the_user(semantic):
    """拆分不能把给用户的说明拆没了：每个指标的 notes 都不能为空。"""
    empty = [m["en"] for m in semantic["metrics"] if not m["notes"]]
    assert empty == [], empty


def test_z_user_text_has_no_view_table_or_column_names(semantic):
    assert check_user_text_has_no_schema_names(semantic) == []


def test_z_schema_names_in_user_text_are_reported(semantic):
    bad = copy.deepcopy(semantic)
    _metric(bad, "price_nzd_per_mwh")["notes"].append("Do not query fact_electricity_price.")
    _metric(bad, "priced_generation_kwh")["definition"] += " Stored as generation_kwh in mart_daily_generation_weighted_price."
    bad["conventions"]["node_id"] += " See v_dim_node and dim_node."
    problems = check_user_text_has_no_schema_names(bad)
    for word in ("fact_electricity_price", "generation_kwh", "mart_daily_generation_weighted_price", "v_dim_node", "dim_node"):
        assert any(f"'{word}'" in p for p in problems), word
