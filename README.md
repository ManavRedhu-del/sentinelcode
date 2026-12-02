# SentinelCode — AI Coding Companion

SentinelCode is a multi-language interactive coding, verification, and learning environment featuring:

- **AST-Verified Differential & Edge-Case Testing** (`engine.py`): Automatically inspects Python functions via `ast.parse()`, synthesizes boundary/normal test vectors, and compares user code against reference solutions in an isolated sandbox.
- **Closed-Loop Chapter & Subtopic Remediation**: Maps compiler/runtime errors and logic/concept gaps directly to the matching chapter and subtopic in `digital_book.json`, with 1-click jump & highlight in the Digital Book.
- **Hybrid In-Browser Execution (WASM / JS)**: Supports deterministic client-side Python (Pyodide WebAssembly) and sandboxed JavaScript execution alongside server-side execution.
- **Persistent Skill Telemetry & Token-Efficiency Metrics**: Tracks cache hits, estimated tokens saved, edge cases tested, and per-language error classes via `GET /api/metrics`.

## Quick Start

```bash
pip install -r requirements.txt
```

Create a `.env` file in `SentinelCode/` (never commit `.env`):

```env
GEMINI_API_KEY=your_api_key_here
```

Start the server:

```bash
python -m uvicorn server:app --host 127.0.0.1 --port 8001
```

Then open `http://127.0.0.1:8001/` in your browser.

For architecture and technical details, see [PATENT_ARCHITECTURE.md](PATENT_ARCHITECTURE.md).
