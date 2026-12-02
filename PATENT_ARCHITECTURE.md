# SentinelCode — Formal System & Patent Architecture Specification

## 1. System Overview & Technical Architecture

SentinelCode is a hybrid local/cloud programming learning and automated code-verification platform combining **deterministic AST-based differential testing**, **in-browser WebAssembly/JS execution**, **closed-loop error-to-curriculum remediation**, and **persistent skill & token-efficiency telemetry**.

```text
+-----------------------------------------------------------------------------+
|                        Client UI (web/index.html)                           |
|  +-----------------+  +--------------------+  +--------------------------+  |
|  | Code Editor &   |  | WASM / In-Browser  |  | Digital Book & 1-Click   |  |
|  | Mode Switcher   |  | Execution Engine   |  | Remediation Jump         |  |
|  | (Run/Test/Prac) |  | (Pyodide + JS)     |  | ([data-rem-ch])          |  |
|  +--------+--------+  +---------+----------+  +------------+-------------+  |
+-----------|---------------------|--------------------------|----------------+
            | HTTP/JSON           | Local Sandbox            | Chapter Index
            v                     v                          |
+------------------------------------------------------------|----------------+
|                     FastAPI Backend (server.py)            |                |
|  +------------------+  +------------------+  +-------------+-------------+  |
|  | /api/practice/*  |  | /api/build       |  | /api/metrics              |  |
|  | (Cached QGen +   |  | (Static + LLM    |  | (Live Telemetry &         |  |
|  |  Grading)        |  |  Repair + Diff)  |  |  Error-by-Lang Counters)  |  |
|  +--------+---------+  +--------+---------+  +-------------+-------------+  |
|           |                     |                          |                |
|           v                     v                          v                |
|  +-----------------------------------------------------------------------+  |
|  |                Core Verification & Remediation (engine.py)            |  |
|  |  1. differential_test_python() -> ast.parse() + _synthesize_vectors() |  |
|  |  2. classify_and_remediate()   -> Canonical Error -> digital_book.json|  |
|  |  3. record_metric() / get_telemetry() -> skill_telemetry.json         |  |
|  +-----------------------------------------------------------------------+  |
+-----------------------------------------------------------------------------+
```

---

## 2. Closed-Loop Remediation & AST Differential Testing Flow

```text
User Code Submission (/api/build or /api/practice/grade)
        |
        +---> [1] Static / LLM Repair & Reference Synthesis
        |           Produces: is_valid, errors, fixed_code / ideal_answer
        |
        +---> [2] AST Inspection (ast.parse)
        |           Extracts top-level function signature & parameter list
        |           Synthesizes boundary & normal test vectors (_synthesize_vectors)
        |           e.g. [], [5], [1, -2, 3, 4] for sequence parameters
        |
        +---> [3] Isolated Differential Sandbox Execution (5s timeout)
        |           Runs User Code vs. Reference/Fixed Code on identical vectors
        |           Outputs structured test_report (function, total, passed, cases)
        |           Increments edge_cases_tested in skill_telemetry.json
        |
        +---> [4] Error Classification & Curriculum Mapping
                    classify_and_remediate(lang, error_text, book_data)
                    Maps error signature (e.g. ZeroDivisionError) ->
                    Exact Chapter in digital_book.json (e.g. Ch. 13: Exceptions)
                    Increments remediations_issued & errors_by_lang[lang][class]
                    |
                    v
            UI renders Test Matrix + Remediation Card with 1-Click Book Jump
```

---

## 3. Summary of Core Technical Mechanisms (Draft Patent Claims Basis)

### Mechanism 1: Error-to-Curriculum Closed-Loop Remediation Engine
- **Component**: `classify_and_remediate()` in `SentinelCode/engine.py` paired with `[data-rem-ch]` navigation in `SentinelCode/web/index.html`.
- **Technical Contribution**: Automatically maps raw compiler, runtime, and differential-test failure traces into canonical error classes (e.g., `ZeroDivisionError`), persists per-language weakness frequencies in `skill_telemetry.json`, and binds each failure directly to the corresponding instructional chapter in `digital_book.json` for single-click contextual remediation.

### Mechanism 2: AST-Verified Differential & Edge-Case Testing Engine
- **Component**: `differential_test_python()` and `_synthesize_vectors()` in `SentinelCode/engine.py`.
- **Technical Contribution**: Parses user-submitted source code via `ast.parse()` to infer function arity and parameter semantics without manual test-case authoring, synthesizes boundary and nominal input vectors, and executes both user code and reference/repaired code inside an isolated subprocess sandbox to detect silent edge-case regressions.

### Mechanism 3: Hybrid Deterministic In-Browser Execution (WebAssembly / Native JS)
- **Component**: `runWasmPython()` (Pyodide v0.26.4 WebAssembly runtime) and sandboxed JS runner controlled by the `⚡ WASM: On/Off` toggle in `SentinelCode/web/index.html`.
- **Technical Contribution**: Offloads deterministic Python and JavaScript execution from remote cloud/server sandboxes directly to the client browser runtime when enabled, reducing server compute load and round-trip latency while preserving server fallback for other languages.

### Mechanism 4: Persistent Skill Telemetry & Token-Efficiency Accounting
- **Component**: `record_metric()`, `get_telemetry()`, and `GET /api/metrics` in `SentinelCode/engine.py` and `SentinelCode/server.py`, surfaced via `#metricsDlg` in the UI.
- **Technical Contribution**: Tracks question-cache hit/miss ratios, estimated LLM tokens saved (`550` tokens per cache hit), edge cases executed, and per-language error class distributions in real time.

---

## 4. Observed Live Verification Benchmarks (Local Server `127.0.0.1:8001`)

Measured against the running FastAPI backend (`server.py` + `engine.py`):

| Operation / Endpoint | Observed Latency | Verified Output / Telemetry |
| :--- | :--- | :--- |
| `POST /api/build` (buggy Python `calc(nums)`) | `3322.3 ms` | `is_valid: false`, `test_report`: `2/3` passed (caught `calc([])` `ZeroDivisionError` vs expected `0`), `remediation`: Ch. 13 `Exceptions` |
| `POST /api/practice/grade` (Python `avg(nums)`) | `1248.2 ms` | `test_report`: `differential: true`, `2/3` passed (caught `avg([])` `ZeroDivisionError`) |
| `POST /api/practice/question` (Cache Miss) | `1448.1 ms` | `cache_misses: 1`, generated `Grocery Receipt Calculator` |
| `POST /api/practice/question` (Cache Hit) | `36.2 ms` | `cache_hits: 1`, `estimated_tokens_saved: 550` (~40x faster than LLM call) |
| `GET /api/metrics` (Post-Run Snapshot) | — | `edge_cases_tested: 6`, `remediations_issued: 1`, `errors_by_lang: {"Python": {"ZeroDivisionError": 1}}` |
