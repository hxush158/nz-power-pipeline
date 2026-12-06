# nz-power-pipeline

Data foundation for an NZ electricity-market analysis agent. It downloads wholesale prices
and generation from the Electricity Authority's EMI website, lands them in Azure, models
them with dbt on Snowflake (and on DuckDB locally), and publishes a small set of mart tables
plus a semantic layer that the ChemQ agent queries through a read-only role.

## Status

| Area | State |
|---|---|
| Prices: 2026-04-01 to 2026-09-30, 183 days, 246 nodes | Done (DuckDB and Snowflake) |
| Generation: 2026-04 to 2026-09, 6 monthly files, EMI estimates in kWh | Done (DuckDB and Snowflake) |
| Node reference data (name, island, zone, region) | Done (EMI NSP table, snapshot 2026-11-06) |
| Infrastructure as code: Azure (Terraform) and Snowflake (Terraform) | Done |
| Semantic layer for the agent (`semantic/nz_power_metrics.yaml`) | Version 2026-11.7, kept in sync with ChemQ |
| Agent evaluation (golden 40 questions + holdout 20) | Questions and answers ready; final measurement in progress |
| Deployment of the agent (Azure Container Apps) and demo | Next |
| Scheduling (Airflow), CI (GitHub Actions), PySpark | Not started; deferred |

## Data flow

```
EMI website -> download (Python)  -> data/raw/prices/*.csv, data/raw/generation/*.csv
            -> upload (Python)    -> Azure ADLS Gen2 (raw container, partitioned by month)
            -> COPY INTO          -> Snowflake RAW
            -> dbt                -> STAGING -> CORE (dimensions, facts) -> MART
            -> semantic layer     -> ChemQ agent (read-only role CHEMQ_REPORTER)
```

The same dbt project runs on DuckDB for fast local development and tests, and on Snowflake
in production. Results are compared between the two engines (see "Two engines" below).

## Architecture: layers and what is exposed

```mermaid
flowchart TB
    subgraph SRC["EMI sources"]
        P["Prices CSV"]
        G["Generation_MD CSV"]
        N["Network Supply Points"]
    end

    ADLS["Azure ADLS Gen2<br/>raw/prices · raw/generation"]
    RAW[("RAW<br/>PRICES_RAW<br/>GENERATION_RAW")]
    STG["STAGING<br/>stg_prices<br/>stg_generation_wide<br/>stg_generation"]
    SEEDS["Seeds<br/>node_reference · fuel_map"]

    subgraph CORE["CORE · internal star schema · NZ_TRANSFORMER only"]
        DIMS["Dimensions<br/>dim_date · dim_trading_period<br/>dim_node · dim_plant"]
        FP["fact_electricity_price"]
        FG["fact_generation"]
    end

    subgraph MART["MART · exposed · NZ_REPORTER read-only"]
        MCP["mart_current_price"]
        MDP["mart_daily_price"]
        VDN["v_dim_node"]
        MDG["mart_daily_generation"]
        MGWP["mart_daily_generation_weighted_price"]
    end

    SEM["Semantic layer<br/>nz_power_metrics.yaml<br/>(whitelist of MART views)"]
    AGENT["ChemQ agent<br/>via CHEMQ_REPORTER"]

    P --> ADLS
    G --> ADLS
    N -. "download + script" .-> SEEDS
    ADLS -- "COPY INTO" --> RAW --> STG
    STG --> FP
    STG --> FG
    STG --> DIMS
    SEEDS --> DIMS

    FP --> MCP
    DIMS --> MCP
    MCP --> MDP
    FP --> VDN
    DIMS --> VDN
    FG --> MDG
    DIMS --> MDG
    FG --> MGWP
    DIMS --> MGWP
    MCP --> MGWP

    MART --> SEM --> AGENT
```

- **Facts and dimensions (CORE)** are the raw material: the finest grain, normalised, internal only. Querying them directly is error-prone (for example `fact_electricity_price` holds both interim and final rows for the same period).
- **Marts (MART)** are the finished, business-ready tables: versions already chosen (final before interim), aggregations and rounding rules written once, so every consumer gets the same answer. A mart can build on another mart (`mart_daily_generation_weighted_price` reuses `mart_current_price`).
- **Exposure is by schema and grants, not by table name.** Mart models set `schema='MART'`. On Snowflake the read-only role `NZ_REPORTER` can use the MART schema and read the tables and views created in it, and has no access to RAW, STAGING or CORE. Locally (DuckDB) everything lives in one schema, so exposure there is by convention and by the semantic layer's whitelist.
- **The semantic layer** (`semantic/nz_power_metrics.yaml`) lists the MART views an agent may query and the pitfalls of each metric.

## dbt models

| Layer | Model | Grain |
|---|---|---|
| staging | `stg_prices`, `stg_generation_wide`, `stg_generation` | one CSV row; one wide generation row (TP1-TP50); trading period x plant x node x network |
| dimension | `dim_date`, `dim_trading_period`, `dim_node`, `dim_plant` | day / day x trading period / node / plant x node x network |
| fact | `fact_electricity_price` | trading period x node x version (interim / final) |
| fact | `fact_generation` | trading period x plant x node x network (estimated kWh) |
| mart | `mart_current_price` | trading period x node (final if available, else interim) |
| mart | `mart_daily_price` | trading day x node |
| mart | `mart_daily_generation` | trading day x island x zone x fuel |
| mart | `mart_daily_generation_weighted_price` | trading day x island x fuel (generation-weighted price, not a demand-side price) |
| view | `v_dim_node` | node, with derived `first_seen_date` |

Lineage graph generated by `dbt docs generate` (`uv run dbt docs serve --project-dir dbt --profiles-dir dbt`):

![dbt lineage graph](docs/images/lineage.png)

Design notes: `docs/model_design.md`. Source data: `docs/data_dictionary.md`.

## Reference data and credits

Node name, island, zone and distribution region come from the Electricity Authority's EMI
**Network Supply Points table** (snapshot 2026-11-06, `dbt/seeds/node_reference.csv`; source
data © Electricity Authority, https://www.emi.ea.govt.nz). Regenerate with
`uv run python -m nzpower.node_reference` after downloading a new snapshot to `data/raw/reference/`.
Mapping rules are specified by the tests in `tests/test_node_reference.py`; 18 transmission-grid nodes
get island and zone from their site and have no region, and node KAW2201 has neither zone nor region
in the source (so region is NULL for 19 nodes).

Generation comes from the EMI **Generation_MD** monthly files (data © Electricity Authority).
The figures are EMI estimates of metered grid injections mapped to plants, not figures reported
by the plants.

## Semantic layer and the agent

`semantic/nz_power_metrics.yaml` is the contract between this project and the ChemQ agent.
It lists the MART views the agent may query, every metric with its column and unit, and the
conventions and pitfalls that decide how a question is answered, for example:

- New Zealand has nodal pricing and no single national price; national questions are answered
  with the benchmark nodes OTA2201 and BEN2201.
- An average across nodes is the plain average of the `mart_current_price` rows in scope, never
  an average of daily averages, and is always described as unweighted with its node count.
- Battery storage appears in the fuel column but is storage, not a fuel; it is left out of total
  generation, generation shares and fuel rankings unless the question is about batteries.
- There is no demand data, so demand-weighted prices cannot be answered; `weighted_avg_price`
  is a supply-side, generation-weighted price.

Each entry is written for two readers: `conventions` and each metric's `definition` and `notes` are plain business language that the agent may cite to the person asking, while `query_rules` and each metric's `query_notes` tell the model which views, columns and algorithms to use and are never shown. A test rejects view, table and column names, and SQL, in the user-facing text.

Every change bumps `version` and is test-first: `tests/test_semantic_layer.py` checks that every
metric's column exists in the marts, that only MART views are exposed, and that each agreed
convention is written down.

## Infrastructure

- `terraform/`: Azure resource group, ADLS Gen2 storage account, `raw` and `tfstate` containers,
  and a monthly budget with alerts. See `terraform/README.md`.
- `terraform/snowflake/`: database `NZ_POWER` with schemas RAW, STAGING, CORE and MART,
  warehouse `WH_XS` (auto-suspend 60 s), a resource monitor, the roles `NZ_LOADER`,
  `NZ_TRANSFORMER` and `NZ_REPORTER`, service users, and the storage integration for the
  `raw/prices/` and `raw/generation/` locations.
- `sql/snowflake/`: stage, RAW table, `COPY INTO` and verification scripts for prices (01-05) and
  generation (06-09).

Secrets are never committed: they come from environment variables, and Snowflake uses key-pair
authentication.

## Run it

Requires [uv](https://docs.astral.sh/uv/). `data/` is not committed.

```bash
uv sync

# 1. Download from EMI
uv run python -m nzpower.ingest --start 2026-04-01 --end 2026-09-30 --kind final --final-grace-days 5
uv run python -m nzpower.generation --start 2026-04 --end 2026-09

# 2. Upload to Azure (needs AZURE_STORAGE_CONNECTION_STRING)
uv run python -m nzpower.upload --dataset prices
uv run python -m nzpower.upload --dataset generation

# 3. Load into Snowflake RAW: run sql/snowflake/01-04 (prices) and 06-09 (generation) as NZ_LOADER

# 4. Build and test with dbt
uv run dbt seed  --project-dir dbt --profiles-dir dbt
uv run dbt build --project-dir dbt --profiles-dir dbt                      # local DuckDB
uv run dbt build --project-dir dbt --profiles-dir dbt --target snowflake   # Snowflake

# 5. Python tests and lint
uv run pytest
uv run ruff check
```

Run dbt from the project root: the raw file paths (`raw_prices_glob`, `raw_generation_glob` in
`dbt/dbt_project.yml`) are relative to it. The Snowflake target reads `SNOWFLAKE_ACCOUNT`,
`DBT_SNOWFLAKE_USER`, `DBT_SNOWFLAKE_PRIVATE_KEY_PATH` and `DBT_ENV_SECRET_SNOWFLAKE_PASSPHRASE`.

## Tests

- **Python (pytest)**: download and upload for prices and generation, node reference mapping,
  and the semantic layer's consistency with the dbt marts.
- **dbt generic tests** (unique, not_null, relationships, accepted_values) in the YAML files.
- **dbt unit tests** with hand-made input rows: `dbt/models/staging/_unit_tests.yml` and
  `dbt/models/marts/_unit_tests.yml` (daylight-saving days, zero and empty periods, two networks
  at one node, weighted price with zero weight).
- **Singular SQL tests** in `dbt/tests/`: row-count reconciliation between staging and facts,
  daylight-saving period counts (46 / 48 / 50), period boundaries in UTC, unique keys, node
  reference coverage, and consistency between the generation marts.

## Two engines

DuckDB and Snowflake differ in rounding, integer division and date handling, so the portable
macros in `dbt/macros/portable.sql` dispatch to an engine-specific version. The two builds are
compared with fingerprints (row counts, sums and sample rows); for example `fact_generation` has
870,466 rows and 21,818,516,933 kWh on both. `scripts/compare_daily_price.py` compares
`mart_daily_price` row by row. Notes: `docs/snowflake_porting_notes.md`.
