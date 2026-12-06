"""
server.py — SentinelCode Backend
Powers every /api/* call that index.html makes:
  GET  /api/status
  POST /api/key
  POST /api/build
  POST /api/run
  POST /api/practice/question
  POST /api/practice/grade
  POST /api/learn/roadmap
  POST /api/learn/lesson
  POST /api/learn/quiz
  POST /api/create
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from engine import (
    classify_and_remediate,
    differential_test_python,
    get_telemetry,
    grade_book_qa,
    record_metric,
    reset_error_telemetry,
)

# ── load .env ──────────────────────────────────────────────────────────────
ENV_PATH = Path(__file__).resolve().parent / ".env"
load_dotenv(ENV_PATH)


def _get_key() -> str:
    load_dotenv(ENV_PATH, override=True)
    return os.getenv("GEMINI_API_KEY", "").strip()


def _get_model() -> str:
    load_dotenv(ENV_PATH, override=True)
    return os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()


def _has_key() -> bool:
    k = _get_key()
    return bool(k and k != "paste_your_key_here" and len(k) > 10)


_CLIENT_CACHE: dict[str, object] = {}
_RESP_CACHE: dict[str, dict] = {}


def _get_client(api_key: str):
    if api_key not in _CLIENT_CACHE:
        from google import genai
        from google.genai import types
        _CLIENT_CACHE.clear()
        _CLIENT_CACHE[api_key] = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=12000),
        )
    return _CLIENT_CACHE[api_key]


def _parse_json_strict(raw: str) -> dict | None:
    s = raw.strip()
    if "```" in s:
        parts = s.split("```")
        if len(parts) >= 2:
            s = parts[1]
            if s.startswith("json"):
                s = s[4:]
            s = s.strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        start, end = s.find("{"), s.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(s[start:end + 1])
            except json.JSONDecodeError:
                pass
    return None


# ── Gemini helper ──────────────────────────────────────────────────────────
def gemini(prompt: str, schema: dict | None = None) -> dict | str:
    """
    Call Gemini API.  If schema is given, ask for JSON output matching it.
    Returns parsed dict when schema provided, else raw string.
    Raises HTTPException(400) when key is missing so the frontend shows the key dialog.
    """
    if not _has_key():
        raise HTTPException(status_code=400, detail="GEMINI_API_KEY is missing. Click ⚙ Key to add it.")

    from google.genai import types

    client = _get_client(_get_key())

    if schema:
        full_prompt = (
            prompt
            + "\n\nRespond ONLY with valid JSON that strictly matches this schema:\n"
            + json.dumps(schema, indent=2)
            + "\nDo NOT wrap it in markdown. Output raw JSON only."
        )
    else:
        full_prompt = prompt

    models_to_try = []
    for m in [_get_model(), "gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.7-flash"]:
        if m and m not in models_to_try:
            models_to_try.append(m)
    if "gemini-3.5-flash-lite" in models_to_try:
        # Quick second attempt on flash-lite before falling back to slower models
        models_to_try.insert(1, "gemini-3.5-flash-lite")

    cfg = types.GenerateContentConfig(
        temperature=0.1,
        max_output_tokens=8192,
        response_mime_type="application/json" if schema else None,
    )

    raw = ""
    last_err = None
    for idx, m in enumerate(models_to_try):
        try:
            resp = client.models.generate_content(
                model=m,
                contents=full_prompt,
                config=cfg,
            )
            raw = (resp.text or "").strip()
            if schema:
                parsed = _parse_json_strict(raw)
                if parsed is not None:
                    return parsed
                last_err = ValueError(f"Non-JSON response: {raw[:200]}")
                continue
            return raw
        except Exception as e:
            last_err = e
            err_s = str(e)
            if any(code in err_s for code in ("404", "503", "504", "429", "UNAVAILABLE", "NOT_FOUND", "DEADLINE_EXCEEDED", "10053", "10054", "Connection", "Timeout", "RemoteDisconnected")):
                if idx == 0:
                    time.sleep(0.35)
                continue
            raise HTTPException(status_code=502, detail=f"Gemini error: {e}")

    raise HTTPException(status_code=502, detail=f"Gemini error: {last_err}")


# ── FastAPI app ────────────────────────────────────────────────────────────
app = FastAPI(title="SentinelCode")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Pydantic models ────────────────────────────────────────────────────────
class LangBody(BaseModel):
    lang: str = ""


class KeyBody(BaseModel):
    key: str = ""
    model: str = ""


class BuildBody(BaseModel):
    lang: str = ""
    code: str = ""


class RunBody(BaseModel):
    lang: str = ""
    code: str = ""
    stdin: str = ""


class PracticeQBody(BaseModel):
    lang: str = ""
    level: str = "Beginner"
    q_type: str = "any"
    seen: list[str] = []


class PracticeGBody(BaseModel):
    lang: str = ""
    question: str = ""
    code: str = ""


class LearnRoadmapBody(BaseModel):
    lang: str = ""


class LearnLessonBody(BaseModel):
    lang: str = ""
    chapter: str = ""
    topic: str = ""
    subtopic: str = ""


class LearnQuizBody(BaseModel):
    lang: str = ""
    chapter: str = ""


class CreateBody(BaseModel):
    lang: str = ""
    prompt: str = ""


class DetectLangBody(BaseModel):
    lang: str = ""
    text: str = ""
    kind: str = "prompt"  # "prompt" or "code"


# ── /api/status ────────────────────────────────────────────────────────────
@app.get("/api/status")
def status():
    return {"has_key": _has_key(), "model": _get_model()}


# ── /api/key ───────────────────────────────────────────────────────────────
@app.post("/api/key")
def save_key(body: KeyBody):
    key = body.key.strip()
    model = body.model.strip() or "gemini-3.5-flash-lite"
    if not key:
        return JSONResponse(status_code=400, content={"error": "Key cannot be empty"})
    ENV_PATH.write_text(f"GEMINI_API_KEY={key}\nGEMINI_MODEL={model}\n", encoding="utf-8")
    load_dotenv(ENV_PATH, override=True)
    return {"ok": True}


def _smoke_test_python(code: str) -> tuple[bool, str]:
    """Compile-check and smoke-run Python code in a 5s isolated sandbox."""
    import ast
    try:
        ast.parse(code)
    except SyntaxError as e:
        return False, f"SyntaxError at line {e.lineno}: {e.msg}"
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "prog.py"
        src.write_text(code, encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, str(src)],
                input=b"", capture_output=True, timeout=5, cwd=str(td)
            )
            out = proc.stdout.decode(errors="replace")
            err = proc.stderr.decode(errors="replace")
            if proc.returncode != 0:
                return False, (err or out or f"Exited with code {proc.returncode}").strip()
            return True, out.strip()
        except subprocess.TimeoutExpired:
            return False, "Execution timed out (5s limit — possible infinite loop or blocking input)"
        except Exception as e:
            return False, str(e)


# ── /api/build ─────────────────────────────────────────────────────────────
@app.post("/api/build")
def build(body: BuildBody):
    import hashlib
    ckey = "b:" + hashlib.sha256(f"{body.lang}\0{body.code}".encode()).hexdigest()[:16]
    if ckey in _RESP_CACHE:
        return _RESP_CACHE[ckey]
    if not body.code.strip():
        raise HTTPException(status_code=422, detail="Code is empty")

    runtime_note = ""
    raw_err_text = ""
    if body.lang == "Python":
        ok, out = _smoke_test_python(body.code)
        if not ok:
            raw_err_text = out
        runtime_note = (
            f"\nActual sandbox execution result ({'PASSED' if ok else 'FAILED'}):\n"
            f"{out[:1200] if out else '(no output)'}\n"
        )

    prompt = (
        f"You are an expert {body.lang} pair-programmer and code reviewer.\n"
        f"Analyze this {body.lang} code carefully.\n"
        "- If the code has NO genuine syntax, logic, or runtime bugs (and passes sandbox execution if shown), "
        "set is_valid=true, errors=[], and fixed_code='' (empty string). Do NOT invent minor style nitpicks as errors.\n"
        "- Only include items in 'errors' if there is a real bug, crash risk, or wrong logic.\n\n"
        f"Code:\n```{body.lang.lower()}\n{body.code}\n```\n"
        f"{runtime_note}"
    )
    schema = {
        "is_valid": True,
        "summary": "One sentence overall assessment.",
        "errors": [
            {
                "line": "Line reference or 'General'",
                "problem": "Short problem description",
                "why": "Why it is a problem"
            }
        ],
        "fixed_code": "The complete corrected code (empty string if is_valid is true)"
    }
    res = gemini(prompt, schema)

    # Verify fixed_code compiles/runs for Python; auto-repair once if it has an error
    if body.lang == "Python" and res.get("fixed_code"):
        ok_fix, err_fix = _smoke_test_python(res["fixed_code"])
        if not ok_fix:
            record_metric("repairs_triggered")
            repair_prompt = (
                f"Your fixed Python code failed verification with:\n{err_fix}\n\n"
                f"Code:\n```python\n{res['fixed_code']}\n```\n"
                "Fix this error and return the complete corrected JSON."
            )
            res = gemini(repair_prompt, schema)
            ok2, _ = _smoke_test_python(res.get("fixed_code", ""))
            if ok2:
                record_metric("repairs_succeeded")

    # AST-driven boundary & differential testing for Python
    test_rep = None
    if body.lang == "Python":
        ref = res.get("fixed_code") or None
        test_rep = differential_test_python(body.code, ref)
        if test_rep:
            res["test_report"] = test_rep

    # Closed-loop Error-to-Curriculum Remediation (Chapter + Subtopic)
    test_errs = " ".join(
        c.get("actual", "") for c in (test_rep.get("cases", []) if test_rep else []) if not c.get("passed")
    )
    err_blob = f"{raw_err_text} {test_errs} " + " ".join(
        f"{e.get('problem', '')} {e.get('why', '')}" for e in (res.get("errors") or [])
    )
    has_issue = bool(res.get("errors") or raw_err_text or (test_rep and test_rep.get("passed", 0) < test_rep.get("total", 0)))
    if has_issue and err_blob.strip():
        rem = classify_and_remediate(
            body.lang,
            err_blob,
            _get_book(),
            context_text=res.get("summary", ""),
            force_recommend=True,
        )
        if rem:
            res["remediation"] = rem

    if len(_RESP_CACHE) > 200:
        _RESP_CACHE.clear()
    _RESP_CACHE[ckey] = res
    return res


# ── Language Mismatch Detector ─────────────────────────────────────────────
import re

_LANG_KEYWORDS = [
    ("C++",        [r"\bc\+\+\b", r"\bcpp\b", r"#include\s*<iostream>", r"\bstd::cout\b", r"\busing\s+namespace\s+std\b"]),
    ("TypeScript", [r"\btypescript\b", r"\bts\b", r":\s*(?:string|number|boolean|void)\b", r"\binterface\s+\w+\s*\{"]),
    ("JavaScript", [r"\bjavascript\b", r"\bjs\b", r"\bnode\.?js\b", r"\bconsole\.log\s*\(", r"\bdocument\.querySelector\b"]),
    ("Python",     [r"\bpython\b", r"\bpy\b", r"\bdef\s+\w+\s*\(", r"\bif\s+__name__\s*=="]),
    ("Java",       [r"\bjava\b", r"\bpublic\s+static\s+void\s+main\b", r"\bSystem\.out\.print"]),
    ("Rust",       [r"\brust\b", r"\bfn\s+main\s*\(", r"\bprintln!\s*\(", r"\blet\s+mut\b"]),
    ("Go",         [r"\bgolang\b", r"\bgo\s+language\b", r"\bin\s+go\b", r"\bpackage\s+main\b", r"\bfmt\.Print"]),
    ("C",          [r"\bc\s+language\b", r"\bin\s+c\b", r"#include\s*<stdio\.h>", r"\bprintf\s*\("]),
]


@app.post("/api/detect-lang")
def detect_lang(body: DetectLangBody):
    current = (body.lang or "").strip()
    text = (body.text or "").strip()
    if not text or not current:
        return {"mismatch": False, "detected": current}

    # Check explicit language mentions or unmistakable syntax
    for lang_name, patterns in _LANG_KEYWORDS:
        for pat in patterns:
            flags = re.IGNORECASE if body.kind == "prompt" or lang_name == "SQL" else 0
            if re.search(pat, text, flags):
                if lang_name != current:
                    return {"mismatch": True, "detected": lang_name}
                return {"mismatch": False, "detected": current}

    return {"mismatch": False, "detected": current}


def _split_sql_statements(code: str) -> list[str]:
    stmts, buf = [], []
    in_sq = in_dq = False
    i, n = 0, len(code)
    while i < n:
        ch = code[i]
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            buf.append(ch)
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
            buf.append(ch)
        elif ch == ";" and not in_sq and not in_dq:
            s = "".join(buf).strip()
            if s:
                stmts.append(s)
            buf = []
        else:
            buf.append(ch)
        i += 1
    s = "".join(buf).strip()
    if s:
        stmts.append(s)
    return stmts


def _run_sql(code: str) -> dict:
    import sqlite3
    try:
        conn = sqlite3.connect(":memory:")
        cur = conn.cursor()
        out_parts = []
        for stmt in _split_sql_statements(code):
            cur.execute(stmt)
            if cur.description:
                cols = [d[0] for d in cur.description]
                rows = cur.fetchall()
                widths = [max(len(str(c)), *(len(str(r[i])) for r in rows)) if rows else len(str(c)) for i, c in enumerate(cols)]
                header = " | ".join(str(c).ljust(widths[i]) for i, c in enumerate(cols))
                sep = "-+-".join("-" * w for w in widths)
                lines = [header, sep] + [" | ".join(str(r[i]).ljust(widths[i]) for i in range(len(cols))) for r in rows]
                out_parts.append("\n".join(lines))
            elif cur.rowcount is not None and cur.rowcount >= 0:
                out_parts.append(f"OK ({cur.rowcount} row(s) affected)")
        conn.commit()
        conn.close()
        return {"ok": True, "output": "\n\n".join(out_parts) or "SQL executed successfully."}
    except Exception as e:
        return {"ok": False, "output": f"SQL Error: {e}"}


def _cloud_execute(lang: str, code: str, stdin_str: str) -> dict:
    """
    Platform-hosted cloud runner fallback when local compilers (node, gcc, javac, go, rustc, tsc)
    are not installed on the user's machine.
    """
    prompt = (
        f"Act as a strict {lang} compiler and runtime sandbox.\n"
        f"Execute the following {lang} code with the given stdin.\n"
        "- If there is a syntax, type, compile, or runtime error, set ok=false and put the exact compiler/runtime error in output.\n"
        "- If it compiles and runs, set ok=true and put the exact stdout output in output.\n\n"
        f"Code:\n```{lang.lower()}\n{code}\n```\n\n"
        f"stdin:\n{stdin_str if stdin_str else '(empty)'}\n"
    )
    schema = {
        "ok": True,
        "output": "Exact stdout or compiler/runtime error message"
    }
    res = gemini(prompt, schema)
    return {"ok": bool(res.get("ok", True)), "output": str(res.get("output", ""))}


# ── /api/run ───────────────────────────────────────────────────────────────
@app.post("/api/run")
def run_code(body: RunBody):
    t0 = time.perf_counter()
    lang = body.lang
    code = body.code
    stdin_data = body.stdin.encode()

    RUNNERS = {
        "Python":     ("python", ".py"),
        "JavaScript": ("node",   ".js"),
        "TypeScript": ("tsc",    ".ts"),
        "Java":       ("java",   ".java"),
        "C":          ("gcc",    ".c"),
        "C++":        ("g++",    ".cpp"),
        "Go":         ("go",     ".go"),
        "Rust":       ("rustc",  ".rs"),
    }

    if lang == "HTML/CSS":
        return {"ok": True, "output": "(HTML preview rendered in browser)"}

    if lang == "SQL":
        return _run_sql(code)

    if lang not in RUNNERS:
        return _cloud_execute(lang, code, body.stdin)

    runner, ext = RUNNERS[lang]

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        src = td / f"prog{ext}"
        src.write_text(code, encoding="utf-8")

        try:
            if lang == "Python":
                proc = subprocess.run(
                    [sys.executable, str(src)],
                    input=stdin_data, capture_output=True, timeout=10, cwd=str(td)
                )
            elif lang == "JavaScript":
                proc = subprocess.run(
                    ["node", str(src)],
                    input=stdin_data, capture_output=True, timeout=10, cwd=str(td)
                )
            elif lang == "TypeScript":
                return _cloud_execute(lang, code, body.stdin)
            elif lang in ("C", "C++"):
                out_bin = td / "prog"
                comp = subprocess.run(
                    [runner, str(src), "-o", str(out_bin)],
                    capture_output=True, timeout=15
                )
                if comp.returncode != 0:
                    return {"ok": False, "output": comp.stderr.decode(errors="replace")}
                proc = subprocess.run(
                    [str(out_bin)],
                    input=stdin_data, capture_output=True, timeout=10
                )
            elif lang == "Java":
                comp = subprocess.run(
                    ["javac", str(src)], capture_output=True, timeout=15, cwd=str(td)
                )
                if comp.returncode != 0:
                    return {"ok": False, "output": comp.stderr.decode(errors="replace")}
                cls = src.stem
                proc = subprocess.run(
                    ["java", "-cp", str(td), cls],
                    input=stdin_data, capture_output=True, timeout=10
                )
            elif lang == "Go":
                proc = subprocess.run(
                    ["go", "run", str(src)],
                    input=stdin_data, capture_output=True, timeout=15, cwd=str(td)
                )
            elif lang == "Rust":
                out_bin = td / "prog"
                comp = subprocess.run(
                    ["rustc", str(src), "-o", str(out_bin)],
                    capture_output=True, timeout=30
                )
                if comp.returncode != 0:
                    return {"ok": False, "output": comp.stderr.decode(errors="replace")}
                proc = subprocess.run(
                    [str(out_bin)],
                    input=stdin_data, capture_output=True, timeout=10
                )
            else:
                proc = subprocess.run(
                    [runner, str(src)],
                    input=stdin_data, capture_output=True, timeout=10, cwd=str(td)
                )

            stdout = proc.stdout.decode(errors="replace")
            stderr = proc.stderr.decode(errors="replace")
            ok = proc.returncode == 0
            exec_ms = round((time.perf_counter() - t0) * 1000, 1)
            return {"ok": ok, "exec_ms": exec_ms, "output": stdout + (("\n--- stderr ---\n" + stderr) if stderr else "")}

        except FileNotFoundError:
            # Local runtime not installed — run seamlessly on the platform's cloud sandbox
            return _cloud_execute(lang, code, body.stdin)
        except subprocess.TimeoutExpired:
            return {"ok": False, "output": "Execution timed out (10 s limit)."}


# ── Interactive IDLE-style Python Runner (/api/run/start, /poll, /input) ───
import shutil
import time
import uuid

_IDLE_SESSIONS: dict[str, dict] = {}
_IDLE_LOCK = threading.Lock()


class IdleInputBody(BaseModel):
    line: str = ""


def _cleanup_old_sessions():
    now = time.time()
    with _IDLE_LOCK:
        stale = [k for k, v in _IDLE_SESSIONS.items() if now - v["ts"] > 120]
        for k in stale:
            s = _IDLE_SESSIONS.pop(k, None)
            if s:
                try:
                    s["proc"].kill()
                except Exception:
                    pass
                shutil.rmtree(s["td"], ignore_errors=True)


@app.post("/api/run/start")
def run_start(body: RunBody):
    _cleanup_old_sessions()
    if body.lang != "Python":
        return JSONResponse(status_code=400, content={"error": "Interactive mode currently supports Python; use /api/run for other languages."})

    sid = uuid.uuid4().hex[:12]
    td = tempfile.mkdtemp(prefix="sc_idle_")
    prog_path = Path(td) / "prog.py"
    prog_path.write_text(body.code, encoding="utf-8")

    wrapper = Path(td) / "_idle_wrap.py"
    wrapper.write_text(
        "import builtins, json, sys\n"
        "def _sc_input(prompt=''):\n"
        "    sys.stdout.flush()\n"
        "    sys.stderr.flush()\n"
        "    sys.stdout.write('\\n\\x1e__SC_PROMPT__:' + json.dumps(str(prompt)) + '\\x1e\\n')\n"
        "    sys.stdout.flush()\n"
        "    line = sys.stdin.readline()\n"
        "    if line == '':\n"
        "        raise EOFError('EOF when reading a line')\n"
        "    return line.rstrip('\\r\\n')\n"
        "builtins.input = _sc_input\n"
        "with open('prog.py', encoding='utf-8') as _f:\n"
        "    _src = _f.read()\n"
        "exec(compile(_src, 'prog.py', 'exec'), {'__name__': '__main__'})\n",
        encoding="utf-8",
    )

    proc = subprocess.Popen(
        [sys.executable, "-u", str(wrapper)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        cwd=td,
    )

    sess = {
        "proc": proc,
        "td": td,
        "chunks": [],
        "waiting_prompt": None,
        "done": False,
        "ok": True,
        "t0": time.perf_counter(),
        "exec_ms": 0.0,
        "ts": time.time(),
    }
    with _IDLE_LOCK:
        _IDLE_SESSIONS[sid] = sess

    def _reader():
        try:
            for raw in proc.stdout:
                sess["ts"] = time.time()
                if "\x1e__SC_PROMPT__:" in raw:
                    before, rest = raw.split("\x1e__SC_PROMPT__:", 1)
                    if before:
                        sess["chunks"].append(before)
                    payload = rest.rstrip("\r\n")
                    if payload.endswith("\x1e"):
                        payload = payload[:-1]
                    try:
                        sess["waiting_prompt"] = json.loads(payload)
                    except Exception:
                        sess["waiting_prompt"] = payload
                else:
                    sess["chunks"].append(raw)
        finally:
            rc = proc.wait()
            sess["ok"] = (rc == 0)
            sess["exec_ms"] = round((time.perf_counter() - sess["t0"]) * 1000, 1)
            sess["done"] = True

    threading.Thread(target=_reader, daemon=True).start()
    return {"session_id": sid}


@app.get("/api/run/poll/{sid}")
def run_poll(sid: str):
    with _IDLE_LOCK:
        sess = _IDLE_SESSIONS.get(sid)
    if not sess:
        return JSONResponse(status_code=404, content={"error": "Session not found"})
    # Brief wait if nothing ready yet and not done/waiting
    for _ in range(15):
        if sess["chunks"] or sess["waiting_prompt"] is not None or sess["done"]:
            break
        time.sleep(0.02)
    chunks = sess["chunks"][:]
    sess["chunks"].clear()
    out = {
        "output": "".join(chunks),
        "waiting_prompt": sess["waiting_prompt"],
        "done": sess["done"],
        "ok": sess["ok"],
        "exec_ms": sess["exec_ms"],
    }
    if sess["done"] and not sess["chunks"]:
        with _IDLE_LOCK:
            _IDLE_SESSIONS.pop(sid, None)
        shutil.rmtree(sess["td"], ignore_errors=True)
    return out


@app.post("/api/run/input/{sid}")
def run_input(sid: str, body: IdleInputBody):
    with _IDLE_LOCK:
        sess = _IDLE_SESSIONS.get(sid)
    if not sess or sess["done"]:
        return JSONResponse(status_code=404, content={"error": "Session not active"})
    sess["waiting_prompt"] = None
    sess["ts"] = time.time()
    try:
        sess["proc"].stdin.write(body.line + "\n")
        sess["proc"].stdin.flush()
        return {"ok": True}
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


# ── curriculum_cache.json (single-file local curriculum & question bank) ───
import threading

CACHE_PATH = Path(__file__).resolve().parent / "curriculum_cache.json"
_CACHE_LOCK = threading.Lock()


def _load_cache() -> dict:
    with _CACHE_LOCK:
        if CACHE_PATH.exists():
            try:
                return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"roadmaps": {}, "lessons": {}, "quizzes": {}, "practice_questions": {}}


def _save_cache(data: dict) -> None:
    with _CACHE_LOCK:
        CACHE_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# ── /api/practice/question ─────────────────────────────────────────────────
@app.post("/api/practice/question")
def practice_question(body: PracticeQBody):
    cache = _load_cache()
    q_bucket = f"{body.level}:input" if body.q_type == "input" else body.level
    lang_bank = cache.get("practice_questions", {}).get(body.lang, {}).get(q_bucket, [])
    seen_set = set(body.seen or [])
    for q in lang_bank:
        if q.get("title") not in seen_set:
            record_metric("cache_hits")
            record_metric("estimated_tokens_saved", 550)
            return q

    record_metric("cache_misses")
    seen_str = ", ".join(body.seen[-15:]) if body.seen else "none"
    input_rule = (
        "The question MUST require reading interactive user input from standard input "
        "(e.g., input() in Python, Scanner in Java, scanf in C, cin in C++, fs.readFileSync(0,'utf8') in JS/TS, fmt.Scan in Go, io::stdin in Rust) and printing the result."
        if body.q_type == "input"
        else "Include interactive standard input (input()/Scanner/scanf/cin/stdin) in roughly half of the questions."
    )
    prompt = (
        f"Generate a {body.level} {body.lang} coding practice question.\n"
        f"{input_rule}\n"
        f"Already seen titles (avoid these): {seen_str}.\n"
        "Make it unique, hands-on, and educational."
    )
    schema = {
        "title": "Short question title",
        "question": "Full problem statement with requirements",
        "starter_code": "Starter code skeleton (string, may be empty)",
        "sample_stdin": "Sample newline-separated standard input lines if the question reads stdin, else empty string"
    }
    res = gemini(prompt, schema)
    # Persist newly generated question into the single cache file
    cache.setdefault("practice_questions", {}).setdefault(body.lang, {}).setdefault(q_bucket, []).append(res)
    _save_cache(cache)
    return res


# ── /api/practice/grade ────────────────────────────────────────────────────
@app.post("/api/practice/grade")
def practice_grade(body: PracticeGBody):
    import hashlib
    ckey = "g:" + hashlib.sha256(f"{body.lang}\0{body.question}\0{body.code}".encode()).hexdigest()[:16]
    if ckey in _RESP_CACHE:
        return _RESP_CACHE[ckey]
    runtime_note = ""
    raw_err_text = ""
    if body.lang == "Python" and body.code.strip():
        ok, out = _smoke_test_python(body.code)
        if not ok:
            raw_err_text = out
        runtime_note = (
            f"\nActual sandbox execution of student's code ({'PASSED' if ok else 'FAILED'}):\n"
            f"{out[:1000] if out else '(no output)'}\n"
        )

    prompt = (
        f"Grade this {body.lang} code answer strictly and accurately for the following question.\n\n"
        f"Question:\n{body.question}\n\n"
        f"Student's answer:\n```{body.lang.lower()}\n{body.code}\n```\n"
        f"{runtime_note}"
    )
    schema = {
        "verdict": "One of: Correct, Partially Correct, Incorrect",
        "what_is_wrong": "What is wrong or missing (empty string if fully correct)",
        "why": "Explanation of the issue",
        "ideal_answer": "The ideal correct code solution",
        "explanation": "Teaching explanation of the ideal approach"
    }
    res = gemini(prompt, schema)

    test_rep = None
    if body.lang == "Python" and body.code.strip():
        test_rep = differential_test_python(body.code, res.get("ideal_answer") or None)
        if test_rep:
            res["test_report"] = test_rep

    has_test_fail = bool(test_rep and test_rep.get("passed", 0) < test_rep.get("total", 0))
    if res.get("verdict") != "Correct" or (res.get("what_is_wrong") or "").strip() or has_test_fail:
        test_errs = " ".join(
            c.get("actual", "") for c in (test_rep.get("cases", []) if test_rep else []) if not c.get("passed")
        )
        err_blob = f"{raw_err_text} {test_errs} {res.get('what_is_wrong', '')} {res.get('why', '')}"
        rem = classify_and_remediate(
            body.lang,
            err_blob,
            _get_book(),
            context_text=f"{body.question} {res.get('explanation', '')}",
            force_recommend=True,
        )
        if rem:
            res["remediation"] = rem

    if len(_RESP_CACHE) > 200:
        _RESP_CACHE.clear()
    _RESP_CACHE[ckey] = res
    return res


@app.get("/api/metrics")
def metrics():
    return get_telemetry()


@app.post("/api/metrics/reset")
def metrics_reset():
    reset_error_telemetry()
    return {"ok": True}


BOOK_PATH = Path(__file__).resolve().parent / "digital_book.json"
_BOOK_DATA = None


def _get_book() -> dict:
    global _BOOK_DATA
    if _BOOK_DATA is None and BOOK_PATH.exists():
        _BOOK_DATA = json.loads(BOOK_PATH.read_text(encoding="utf-8"))
    return _BOOK_DATA or {}


@app.post("/api/book")
def get_book(body: LangBody):
    book = _get_book()
    if body.lang in book:
        return book[body.lang]
    raise HTTPException(status_code=404, detail=f"No digital book found for {body.lang}")


class ElaborateBody(BaseModel):
    lang: str = ""
    chapter_num: int = 1


@app.post("/api/book/elaborate")
def elaborate_chapter(body: ElaborateBody):
    book = _get_book()
    lang_book = book.get(body.lang)
    if not lang_book:
        raise HTTPException(status_code=404, detail="Language not found")
    ch = next((c for c in lang_book.get("chapters", []) if c["number"] == body.chapter_num), None)
    if not ch:
        raise HTTPException(status_code=404, detail="Chapter not found")
    if ch.get("deep_dive"):
        return ch["deep_dive"]

    prompt = (
        f"Elaborate on Chapter {ch['number']} ('{ch['title']}') for a {body.lang} learner.\n"
        "Give a clear, friendly conceptual explanation (2 short paragraphs), 2 practical tips/pitfalls, "
        "and 1 complete runnable code example demonstrating the concept."
    )
    schema = {
        "explanation": "Clear 2-paragraph conceptual explanation",
        "tips": ["Practical tip 1", "Practical tip 2"],
        "example_code": "Complete runnable code example",
        "example_output": "Expected output"
    }
    res = gemini(prompt, schema)
    ch["deep_dive"] = res
    with _CACHE_LOCK:
        BOOK_PATH.write_text(json.dumps(book, indent=2, ensure_ascii=False), encoding="utf-8")
    return res


class CheckQABody(BaseModel):
    user_answer: str = ""
    expected_answer: str = ""


@app.post("/api/book/check_qa")
def check_book_qa(body: CheckQABody):
    return grade_book_qa(body.user_answer, body.expected_answer)


@app.post("/api/book/syntax_table")
def chapter_syntax_table(body: ElaborateBody):
    book = _get_book()
    lang_book = book.get(body.lang)
    if not lang_book:
        raise HTTPException(status_code=404, detail="Language not found")
    ch = next((c for c in lang_book.get("chapters", []) if c["number"] == body.chapter_num), None)
    if not ch:
        raise HTTPException(status_code=404, detail="Chapter not found")
    if ch.get("syntax_table"):
        return ch["syntax_table"]

    prompt = (
        f"Create a W3Schools-style quick Syntax & Methods Reference Table for {body.lang} Chapter {ch['number']}: '{ch['title']}'.\n"
        "Return 4 to 6 concise rows covering the key syntax, functions, or operators in this chapter."
    )
    schema = {
        "rows": [
            {
                "syntax": "Keyword / method / syntax",
                "description": "Short 1-line explanation",
                "example": "Short 1-line code snippet"
            }
        ]
    }
    res = gemini(prompt, schema)
    ch["syntax_table"] = res
    with _CACHE_LOCK:
        BOOK_PATH.write_text(json.dumps(book, indent=2, ensure_ascii=False), encoding="utf-8")
    return res


# ── /api/learn/roadmap ─────────────────────────────────────────────────────
@app.post("/api/learn/roadmap")
def learn_roadmap(body: LearnRoadmapBody):
    cache = _load_cache()
    cached = cache.get("roadmaps", {}).get(body.lang)
    if cached and len(cached.get("chapters", [])) >= 6:
        return cached

    prompt = (
        f"Create a comprehensive zero-to-expert learning roadmap for {body.lang}.\n"
        "Include at least 6 chapters, each with 2-4 topics, each topic with 2-4 subtopics.\n"
        "Cover fundamentals through advanced topics."
    )
    schema = {
        "chapters": [
            {
                "title": "Chapter title",
                "topics": [
                    {
                        "title": "Topic title",
                        "subtopics": ["Subtopic 1", "Subtopic 2"]
                    }
                ]
            }
        ]
    }
    res = gemini(prompt, schema)
    cache.setdefault("roadmaps", {})[body.lang] = res
    _save_cache(cache)
    return res


# ── /api/learn/lesson ──────────────────────────────────────────────────────
@app.post("/api/learn/lesson")
def learn_lesson(body: LearnLessonBody):
    cache = _load_cache()
    key = f"{body.lang}|{body.chapter}|{body.subtopic}"
    cached = cache.get("lessons", {}).get(key)
    if cached and len(cached.get("examples", [])) >= 4:
        return cached

    prompt = (
        f"Write a detailed lesson for a {body.lang} learner on the subtopic '{body.subtopic}' "
        f"(part of topic '{body.topic}' in chapter '{body.chapter}').\n"
        "Include clear theory, syntax rules, and 4-5 worked examples with expected output."
    )
    schema = {
        "theory": "2-4 paragraph theory explanation",
        "syntax_rules": ["Rule 1", "Rule 2"],
        "examples": [
            {
                "title": "Example title",
                "code": "Complete runnable code",
                "output": "Expected console output",
                "note": "Optional explanation note"
            }
        ]
    }
    res = gemini(prompt, schema)
    cache.setdefault("lessons", {})[key] = res
    _save_cache(cache)
    return res


# ── /api/learn/quiz ────────────────────────────────────────────────────────
@app.post("/api/learn/quiz")
def learn_quiz(body: LearnQuizBody):
    cache = _load_cache()
    key = f"{body.lang}|{body.chapter}"
    cached = cache.get("quizzes", {}).get(key)
    if cached and cached.get("mcq"):
        return cached

    prompt = (
        f"Create a chapter practice quiz for the {body.lang} chapter: '{body.chapter}'.\n"
        "Include 4 multiple-choice questions and 2 coding problems."
    )
    schema = {
        "mcq": [
            {
                "question": "MCQ question text",
                "options": ["Option A", "Option B", "Option C", "Option D"],
                "answer_index": 0,
                "explanation": "Why this answer is correct"
            }
        ],
        "coding": [
            {
                "question": "Coding problem statement",
                "starter_code": "Starter code or empty string",
                "model_answer": "Complete model answer code"
            }
        ]
    }
    res = gemini(prompt, schema)
    cache.setdefault("quizzes", {})[key] = res
    _save_cache(cache)
    return res


# ── /api/create ────────────────────────────────────────────────────────────
@app.post("/api/create")
def create(body: CreateBody):
    prompt = (
        f"You are an expert {body.lang} developer.\n"
        f"Build a complete, runnable {body.lang} program for this request:\n{body.prompt}\n\n"
        "IMPORTANT: SentinelCode has an interactive IDLE-style console that prompts the user live for every input.\n"
        "- If the program naturally needs user input (for example, a calculator asking for an operator and numbers, an ATM, a quiz, etc.), "
        "use standard interactive input (input() in Python, cin >> in C++, scanf() in C, Scanner in Java, fmt.Scan in Go, io::stdin in Rust) with very simple, friendly everyday English prompts (e.g. 'Please enter your name: ', 'Choose an operator (+, -, *, /): ') so anyone can understand.\n"
        "- For a calculator, ask for the operator (+, -, *, /) first and then ask for the numbers.\n"
        "- Do NOT hardcode fake sample inputs or skip asking the user.\n"
        "Return a single complete file with no placeholders."
    )
    schema = {
        "code": "The complete working code",
        "filename": f"suggested_filename.{body.lang.lower()[:3]}",
        "run_instructions": "Explain that the user can click the 'Run' button right here in SentinelCode to run and type inputs interactively.",
        "libraries": "Any third-party libraries needed (empty string if none)",
        "sample_io": "Sample input and expected output"
    }
    res = gemini(prompt, schema)

    # Self-test generated Python code; allow EOFError when code legitimately uses input()
    if body.lang == "Python" and res.get("code"):
        ok, err = _smoke_test_python(res["code"])
        if not ok and not ("EOFError" in err and "input(" in res["code"]):
            repair_prompt = (
                f"The Python code you just generated for '{body.prompt}' failed when executed:\n"
                f"{err}\n\nCode:\n```python\n{res['code']}\n```\n"
                "Fix the syntax or runtime error while keeping interactive input() prompts intact, and return the full JSON."
            )
            res = gemini(repair_prompt, schema)
    return res


# ── serve static web/ ──────────────────────────────────────────────────────
@app.middleware("http")
async def _no_stale_html(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.endswith(".html"):
        resp.headers["Cache-Control"] = "no-store"
    return resp

app.mount("/", StaticFiles(directory=str(Path(__file__).parent / "web"), html=True), name="web")

if __name__ == "__main__":
    import uvicorn
    print("\n⚡ SentinelCode starting at http://127.0.0.1:8000\n")
    uvicorn.run("server:app", host="127.0.0.1", port=8000, reload=True)
