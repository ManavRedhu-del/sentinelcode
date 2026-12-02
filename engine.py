"""
engine.py — Patent-Grade Technical Core for SentinelCode
Implements:
  1. Error-to-Curriculum Closed-Loop Remediation Engine
  2. AST-Verified Boundary & Differential Testing Engine
  3. Telemetry & Benchmark Metrics Store (skill_telemetry.json)
"""

import ast
import json
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

TELEMETRY_PATH = Path(__file__).resolve().parent / "skill_telemetry.json"
_LOCK = threading.Lock()

# Maps error patterns -> (canonical_error_class, keyword_to_match_chapter_title, remediation_tip)
_ERROR_RULES = [
    (r"ZeroDivisionError|division by zero|divide by zero",
     "ZeroDivisionError", ["exception", "operator", "control", "decision", "error"],
     "Guard denominators against 0 (e.g. if b == 0) or handle ZeroDivisionError with try/except."),
    (r"IndexError|ArrayIndexOutOfBounds|index out of range|slice bounds",
     "IndexBoundsError", ["list", "array", "slice", "collection"],
     "Verify collection length (len(arr) > idx) and handle empty lists before indexing."),
    (r"KeyError|key not found",
     "KeyLookupError", ["dictionar", "map", "collection"],
     "Use safe lookup methods like dict.get(key, default) or check key membership first."),
    (r"TypeError|incompatible types|cannot convert|mismatched types|not assignable",
     "TypeMismatchError", ["variable", "type", "basic types"],
     "Ensure operand and parameter types match; cast strings with int()/float() before arithmetic."),
    (r"ValueError|invalid literal|ParseIntError|NumberFormatException",
     "ValueParseError", ["string", "input", "exception", "error"],
     "Validate and sanitize user input inside try/except before parsing to numbers."),
    (r"SyntaxError|IndentationError|expected ';'|unexpected token|parse error",
     "SyntaxStructureError", ["introduction", "structure", "setup", "first program"],
     "Check indentation (4 spaces in Python), matching brackets/quotes, and statement terminators."),
    (r"NameError|undefined|cannot find symbol|not declared",
     "ScopeResolutionError", ["variable", "function", "scope", "method"],
     "Declare/initialize variables before use and verify function/variable spelling and scope."),
    (r"RecursionError|StackOverflowError|maximum recursion",
     "RecursionTerminationError", ["function", "method", "loop"],
     "Ensure your recursive function has an unreachable-proof base case that converges."),
    (r"NullPointerException|NoneType|nil pointer|null reference|cannot read propert",
     "NullReferenceError", ["narrowing", "option", "exception", "pointer", "error"],
     "Check for None/null/nil before accessing attributes or dereferencing."),
    (r"borrow of moved value|cannot borrow|use after free|segmentation fault|dangling",
     "OwnershipMemoryError", ["ownership", "pointer", "reference", "borrowing", "memory"],
     "Review ownership/borrowing rules or pointer lifetimes before accessing moved/freed memory."),
]


def _load_telemetry() -> dict:
    with _LOCK:
        if TELEMETRY_PATH.exists():
            try:
                return json.loads(TELEMETRY_PATH.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "metrics": {
                "cache_hits": 0,
                "cache_misses": 0,
                "estimated_tokens_saved": 0,
                "repairs_triggered": 0,
                "repairs_succeeded": 0,
                "edge_cases_tested": 0,
                "remediations_issued": 0,
            },
            "errors_by_lang": {}
        }


def _save_telemetry(data: dict) -> None:
    with _LOCK:
        TELEMETRY_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def record_metric(key: str, delta: int = 1) -> None:
    data = _load_telemetry()
    m = data.setdefault("metrics", {})
    m[key] = m.get(key, 0) + delta
    _save_telemetry(data)


def get_telemetry() -> dict:
    return _load_telemetry()


def reset_error_telemetry() -> None:
    data = _load_telemetry()
    data["errors_by_lang"] = {}
    data.setdefault("metrics", {})["remediations_issued"] = 0
    _save_telemetry(data)


_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "you",
    "code", "program", "write", "using", "should", "wrong", "answer", "missing",
    "value", "error", "result", "check", "input", "output", "return", "python",
    "java", "rust", "javascript", "typescript", "cpp", "does", "not", "only",
}


def _pick_subtopic(chapter: dict, text: str, keywords: list[str]) -> str | None:
    """Select the most relevant subtopic heading inside a Digital Book chapter."""
    headings = [b.get("text", "").strip() for b in chapter.get("blocks", []) if b.get("type") == "heading" and b.get("text", "").strip()]
    if not headings:
        return None
    core_headings = [h for h in headings if not h.lower().startswith("more example")]
    candidates = core_headings if core_headings else headings

    tokens = set(re.findall(r"[a-z0-9_]+", (text or "").lower())) - _STOPWORDS
    kw_set = set(k.lower() for k in (keywords or []))

    best_h = candidates[0]
    best_score = -1
    for h in candidates:
        hl = h.lower()
        htoks = set(re.findall(r"[a-z0-9_]+", hl)) - _STOPWORDS
        score = len(htoks & tokens) * 3 + sum(4 for k in kw_set if k in hl)
        if score > best_score:
            best_score = score
            best_h = h
    return best_h


def _score_chapter(chapter: dict, tokens: set[str]) -> int:
    """Score how well a Digital Book chapter matches the given error/question tokens."""
    title_toks = set(re.findall(r"[a-z0-9_]+", chapter.get("title", "").lower())) - _STOPWORDS
    heading_toks = set()
    prose_toks = set()
    for b in chapter.get("blocks", []):
        bt = b.get("type")
        txt = (b.get("text") or "").lower()
        if bt == "heading" and not txt.startswith("more example"):
            heading_toks.update(re.findall(r"[a-z0-9_]+", txt))
        elif bt == "prose":
            prose_toks.update(re.findall(r"[a-z0-9_]+", txt))
    heading_toks -= _STOPWORDS
    prose_toks -= _STOPWORDS
    # Also match stem prefixes (e.g., loop/loops, list/lists, function/functions)
    def stem_overlap(a: set[str], b: set[str]) -> int:
        return sum(1 for x in a if any(x == y or (len(x) > 3 and len(y) > 3 and (x.startswith(y[:4]) or y.startswith(x[:4]))) for y in b))
    return stem_overlap(title_toks, tokens) * 8 + stem_overlap(heading_toks, tokens) * 4 + len(prose_toks & tokens)


def classify_and_remediate(
    lang: str,
    error_text: str,
    book_data: dict,
    context_text: str = "",
    force_recommend: bool = False,
) -> dict | None:
    """
    Closed-loop error-to-curriculum mapper:
    Detects error class from compiler/runtime/grading output, updates skill telemetry,
    and maps to the exact matching chapter and subtopic in digital_book.json.
    """
    combined = f"{error_text or ''} {context_text or ''}".strip()
    if not combined:
        return None

    matched_class = None
    keywords = []
    tip = ""
    for pat, err_cls, kws, rule_tip in _ERROR_RULES:
        if re.search(pat, error_text or "", re.IGNORECASE) or (
            force_recommend and re.search(pat, combined, re.IGNORECASE)
        ):
            matched_class = err_cls
            keywords = kws
            tip = rule_tip
            break

    lang_book = book_data.get(lang, {})
    chapters = lang_book.get("chapters", [])
    if not chapters:
        return None

    target_ch = None
    if matched_class:
        for kw in keywords:
            found = next((c for c in chapters if kw in c.get("title", "").lower()), None)
            if found:
                target_ch = found
                break
        if not target_ch:
            target_ch = chapters[0]
    elif force_recommend:
        matched_class = "ConceptOrLogicGap"
        tip = "Review this chapter and subtopic to strengthen the core concept and fix the issue found in your answer."
        toks = set(re.findall(r"[a-z0-9_]{3,}", combined.lower())) - _STOPWORDS
        target_ch = max(chapters, key=lambda c: _score_chapter(c, toks))
    else:
        return None

    # Update persistent skill-weakness telemetry
    data = _load_telemetry()
    lang_errs = data.setdefault("errors_by_lang", {}).setdefault(lang, {})
    lang_errs[matched_class] = lang_errs.get(matched_class, 0) + 1
    data.setdefault("metrics", {})["remediations_issued"] = data["metrics"].get("remediations_issued", 0) + 1
    _save_telemetry(data)

    subtopic = _pick_subtopic(target_ch, combined, keywords)

    return {
        "error_class": matched_class,
        "chapter_num": target_ch["number"],
        "chapter_title": target_ch["title"],
        "subtopic": subtopic,
        "tip": tip,
        "occurrences": lang_errs[matched_class],
    }


def _synthesize_vectors(arg_names: list[str]) -> list[tuple]:
    """Generate deterministic boundary & normal test vectors from parameter names."""
    if not arg_names:
        return [()]

    def choices_for(name: str) -> list:
        n = name.lower()
        if any(k in n for k in ("nums", "arr", "list", "items", "scores", "xs", "vals")):
            return [[], [5], [1, -2, 3, 4]]
        if any(k in n for k in ("str", "text", "word", "name", "msg", "char", "s")):
            return ["", "a", "Sentinel"]
        return [0, -1, 5]

    per_arg = [choices_for(a) for a in arg_names]
    vectors = []
    # Case 0: boundary/empty/zero; Case 1: single/negative; Case 2: normal
    for i in range(3):
        vectors.append(tuple(opts[i] for opts in per_arg))
    return vectors


def differential_test_python(user_code: str, ref_code: str | None = None) -> dict | None:
    """
    AST-driven boundary & differential test runner for Python functions.
    Detects top-level function signature, synthesizes boundary vectors,
    runs user_code (and ref_code if available) in an isolated sandbox,
    and returns a structured test_report.
    """
    try:
        tree = ast.parse(user_code)
    except SyntaxError:
        return None

    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    if not funcs:
        return None

    fn = funcs[0]
    arg_names = [a.arg for a in fn.args.args]
    if len(arg_names) > 4:
        return None

    vectors = _synthesize_vectors(arg_names)

    def run_vectors(code_str: str) -> list[dict]:
        harness = (
            "import json\n"
            f"{code_str}\n\n"
            f"_fn = globals().get({fn.name!r})\n"
            f"_vecs = {json.dumps(vectors)}\n"
            "_out = []\n"
            "for _v in _vecs:\n"
            "    try:\n"
            "        _res = _fn(*_v)\n"
            "        _out.append({'ok': True, 'val': repr(_res)})\n"
            "    except Exception as _e:\n"
            "        _out.append({'ok': False, 'val': f'{type(_e).__name__}: {_e}'})\n"
            "print('__SENTINEL_DIFF__' + json.dumps(_out))\n"
        )
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "diff_test.py"
            src.write_text(harness, encoding="utf-8")
            try:
                proc = subprocess.run(
                    [sys.executable, str(src)],
                    input=b"", capture_output=True, timeout=5, cwd=str(td)
                )
                stdout = proc.stdout.decode(errors="replace")
                for line in stdout.splitlines():
                    if line.startswith("__SENTINEL_DIFF__"):
                        return json.loads(line[len("__SENTINEL_DIFF__"):])
            except Exception:
                pass
        return [{"ok": False, "val": "Execution error"} for _ in vectors]

    user_results = run_vectors(user_code)
    ref_results = run_vectors(ref_code) if ref_code else None

    cases = []
    passed_count = 0
    for i, vec in enumerate(vectors):
        u = user_results[i]
        arg_str = ", ".join(repr(x) for x in vec)
        call_str = f"{fn.name}({arg_str})"
        if ref_results is not None:
            r = ref_results[i]
            is_pass = bool(u["ok"] and r["ok"] and u["val"] == r["val"])
            expected_str = r["val"]
        else:
            is_pass = bool(u["ok"])
            expected_str = "No crash"

        if is_pass:
            passed_count += 1
        cases.append({
            "call": call_str,
            "actual": u["val"],
            "expected": expected_str,
            "passed": is_pass
        })

    record_metric("edge_cases_tested", len(cases))
    return {
        "function": fn.name,
        "total": len(cases),
        "passed": passed_count,
        "differential": ref_results is not None,
        "cases": cases,
    }


def grade_book_qa(user_answer: str, expected_answer: str) -> dict:
    """
    Zero-token deterministic Q&A grader (W3Schools-style instant concept check).
    Compares key programming tokens & concepts without calling any LLM.
    """
    ua = (user_answer or "").strip()
    ea = (expected_answer or "").strip()
    if not ua:
        return {"status": "Needs Review", "score": 0, "feedback": "Enter an answer first or view the solution."}
    if not ea:
        return {"status": "Correct", "score": 100, "feedback": "Answer recorded."}

    def toks(s: str) -> set[str]:
        raw = set(re.findall(r"[a-z0-9_+#]+", s.lower()))
        return raw - _STOPWORDS

    u_toks = toks(ua)
    e_toks = toks(ea)
    if not e_toks:
        return {"status": "Correct", "score": 100, "feedback": "Answer recorded."}

    matched = [t for t in e_toks if t in u_toks or any(len(t) > 3 and len(u) > 3 and (u.startswith(t[:4]) or t.startswith(u[:4])) for u in u_toks)]
    pct = min(100, round((len(matched) / len(e_toks)) * 100))
    missing = [t for t in sorted(e_toks) if t not in matched][:3]

    if pct >= 60 or ua.lower() in ea.lower() and len(ua) >= 4:
        return {"status": "Correct", "score": max(pct, 75), "feedback": f"✓ Great! Key concepts matched ({max(pct, 75)}%)."}
    if pct >= 25:
        miss_txt = f" Try including: {', '.join(missing)}." if missing else ""
        return {"status": "Partially Correct", "score": pct, "feedback": f"◐ Almost there ({pct}%).{miss_txt}"}
    miss_txt = f" Key terms: {', '.join(missing)}." if missing else ""
    return {"status": "Needs Review", "score": pct, "feedback": f"✕ Review the solution below.{miss_txt}"}
