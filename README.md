# Operator Agent System (`trp2-week3-operator-agent`)

Persistent multi-agent sales and pilot-delivery operator built with **LangGraph (`StateGraph` + `SqliteSaver`)**, SQLite 3-scope memory, schema-validated YAML registries, deterministic policy gating, and Sim Hours `operator@1.0.0` Relay transport.

## Quick Start
Install dependencies: `pip install -r requirements.txt`
Configure `.env` with `GEMINI_API_KEY` (and `SIMHOURS_OPERATOR_RELAY_KEY` for Sim Hours Relay).

- Run local 4-week sales cycle (32 prospects): `python -m market.prospects && python -m scripts.run_sales_week`
- Run `pass^3` regression evals & benchmark: `python -m evals.run_evals && python -m scripts.benchmark_architecture`
- Run Sim Hours `operator@1.0.0` Relay worker: `python -m plugin.relay_worker`

## Credits & Attribution
- **Reused Infrastructure:** HTTP Relay pooling (`requests.Session` + `HTTPAdapter`) and Gemini JSON call pattern adapted from my Week 2 repository (`../week2/trp2-week2-delivery-harness/relay_worker.py`); open-source libraries: `langgraph`, `langgraph-checkpoint-sqlite`, `pydantic`, `pyyaml`, `requests`, `python-dotenv`.
- **My Own Parts:** All Week 3 registries (`registries/`), 3-scope memory & idempotency store (`plugin/store.py`), context assembly & compaction (`plugin/context_builder.py`), deterministic policy & prompt-injection gate (`plugin/policy_gate.py`), LangGraph workflow (`plugin/graph.py`), Relay adapter (`plugin/relay_worker.py`), 32-prospect simulator (`market/`), and `pass^3` eval suite (`evals/`).
