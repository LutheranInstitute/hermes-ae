"""walk_plan · ae.walk/0.1 — the bridge between Hermes and the on-page Asimov walker.

Deterministic, stdlib only, model-agnostic. Builds a short guided tour (a *proposal*)
from a read-only DOM digest, seals it with a sha-256 receipt linked to a local
hash chain, and hands it to the page. The page shows it to a human, who holds a
button to approve it; only then does Asimov walk.

    HUMAN://ROOT → viewport_dom digest → walk_plan → page play() → human hold → receipt

This module never clicks, never types, never writes to the network and never
calls a language model. With ``{"url": ...}`` it performs one HTTP GET of the
page's static HTML (read-only) and projects the same bounded digest that
hermes-ae ``viewport_dom`` produces.

El agente propone. El humano comprueba y decide.
"""
import hashlib, json, os, re, unicodedata, urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

SCHEMA = "ae.walk/0.1"
AUTHORITY = "HUMAN://ROOT"
VERBS = ("walkTo", "point", "wave", "nod", "say")
NEEDS_TARGET = ("walkTo", "point")
LANGS = ("es", "en", "pt")
CAPS = {"landmarks": 24, "controls": 48, "headings": 24, "slots": 48}
MAX_STEPS = 8          # what walk_plan emits
MAX_STEPS_ACCEPT = 16  # what a hand-edited plan may carry (the page uses the same bound)
MAX_TEXT = 280
MAX_FETCH = 2_000_000
UA = "hermes-asimov-walker/0.1 (+https://github.com/LutheranInstitute/asimov-walker; read-only)"


# ---------------------------------------------------------------- canonical form

def canon(obj):
    """Canonical JSON: sorted keys, no spaces, UTF-8 kept. The page's canon() matches it byte for byte."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def digest_sha256(dom):
    """Same digest hermes-ae viewport_dom computes: json.dumps(sort_keys, ensure_ascii=False)."""
    return sha256(json.dumps(dom, sort_keys=True, ensure_ascii=False))


def plan_body(plan):
    """What the plan receipt seals: everything a human approves, plus its place in the chain."""
    body = {k: plan[k] for k in ("schema", "page", "dom_digest_sha256", "steps", "created")}
    if plan.get("goal"):
        body["goal"] = plan["goal"]
    r = plan.get("receipt") or {}
    body["prev"] = r.get("prev", "GENESIS")
    body["authority"] = AUTHORITY
    return body


def plan_sha256(plan):
    return sha256(canon(plan_body(plan)))


def decision_sha256(rec):
    """Page-side APPROVED/REFUSED receipt: sha-256 of every field but sha256 itself."""
    return sha256(canon({k: v for k, v in rec.items() if k != "sha256"}))


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------- local receipt chain (hermes-ae format)

def ledger_path():
    p = os.environ.get("HERMES_WALKER_LEDGER")
    if p:
        return Path(p).expanduser()
    home = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes")).expanduser()
    return home / "asimov-walker-receipts.jsonl"


def _lines(path):
    if not path.exists():
        return []
    return [x for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def ledger_head(path=None):
    lines = _lines(path or ledger_path())
    if not lines:
        return "GENESIS"
    try:
        return json.loads(lines[-1])["hash"]
    except Exception:
        return "GENESIS"


def append_receipt(action, detail, path=None):
    """One JSONL entry {ts, action, authority, prev, detail, hash} — same shape as hermes-ae RECEIPTS.md."""
    path = path or ledger_path()
    e = {"ts": now_iso(), "action": action, "authority": AUTHORITY, "prev": ledger_head(path), "detail": detail}
    e["hash"] = sha256(json.dumps(e, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")
    return e


def verify_chain(path=None):
    lines = _lines(path or ledger_path())
    prev = "GENESIS"
    for i, line in enumerate(lines):
        e = json.loads(line)
        h = e.pop("hash", None)
        if e.get("prev") != prev:
            return {"success": False, "count": len(lines), "head": prev, "broken_at": i}
        if sha256(json.dumps(e, sort_keys=True, ensure_ascii=False, separators=(",", ":"))) != h:
            return {"success": False, "count": len(lines), "head": prev, "broken_at": i}
        prev = h
    return {"success": True, "count": len(lines), "head": prev, "broken_at": None}


# ---------------------------------------------------------------- static HTML → bounded digest

_SKIP = {"script", "style", "template", "noscript", "svg", "head", "asimov-walker"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_LANDMARK_TAGS = {"header", "nav", "main", "aside", "footer"}
_CONTROL_TAGS = {"button", "input", "textarea", "select"}
_HEADINGS = {"h1", "h2", "h3", "h4"}
_INLINE = {"b", "i", "em", "strong", "code", "small", "abbr", "mark", "sup", "sub", "u", "s", "q", "kbd", "var"}


def _ws(s):
    return re.sub(r"\s+", " ", s or "").strip()


class _Projector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []      # open elements: dict(tag, attrs, rec, text[], hidden)
        self.items = []      # (order, kind, rec, node)
        self.title = ""
        self._in_title = False
        self.order = 0
        self.ids = {}

    def _hidden(self, a):
        st = (a.get("style") or "").replace(" ", "").lower()
        return ("hidden" in a or a.get("aria-hidden") == "true" or "display:none" in st
                or "visibility:hidden" in st or (a.get("type") or "").lower() == "hidden")

    def _gap(self, tag):  # innerText puts a break between blocks; keep words apart
        if tag not in _INLINE:
            for n in self.stack:
                n["text"].append(" ")

    def handle_starttag(self, tag, attrs):
        self._gap(tag)
        a = {k: (v if v is not None else "") for k, v in attrs}
        if tag == "title":
            self._in_title = True
        if a.get("id"):
            self.ids[a["id"]] = self.ids.get(a["id"], 0) + 1
        parent_hidden = bool(self.stack) and self.stack[-1]["hidden"]
        node = {"tag": tag, "attrs": a, "text": [], "hidden": parent_hidden or tag in _SKIP or self._hidden(a), "kinds": []}
        if not node["hidden"]:
            role = a.get("role", "")
            kinds = []
            if tag in _LANDMARK_TAGS or role in ("main", "navigation"):
                kinds.append("landmarks")
            if tag in _CONTROL_TAGS or (tag == "a" and "href" in a) or role == "button":
                kinds.append("controls")
            if tag in _HEADINGS:
                kinds.append("headings")
            if "data-slot" in a:
                kinds.append("slots")
            node["kinds"] = kinds
            if kinds:
                self.order += 1
                node["order"] = self.order
        if tag in _VOID:
            self._close(node)
        else:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID and self.stack and self.stack[-1]["tag"] == tag:
            self._close(self.stack.pop())

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        self._gap(tag)
        if not any(n["tag"] == tag for n in self.stack):
            return
        while self.stack:
            n = self.stack.pop()
            self._close(n)
            if n["tag"] == tag:
                break

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        for n in self.stack:
            if not n["hidden"]:
                n["text"].append(data)

    def _close(self, n):
        if not n.get("kinds"):
            return
        a = n["attrs"]
        label = a.get("aria-label") or a.get("title") or ""
        text = _ws(label or "".join(n["text"]) or a.get("value", "") or a.get("placeholder", ""))
        cls = a.get("class", "")
        rec = {"tag": n["tag"], "role": a.get("role", ""), "id": a.get("id", ""), "cls": cls[:120],
               "slot": a.get("data-slot", ""), "text": text[:180], "href": a.get("href", ""),
               "rect": None, "visible": True}
        for k in n["kinds"]:
            self.items.append((n["order"], k, rec))

    def close(self):
        super().close()
        while self.stack:
            self._close(self.stack.pop())


def project_html(html, url=""):
    """Bounded, read-only projection of static HTML in the viewport_dom digest shape.

    Static HTML has no layout, so rect is null and viewport/document are empty; DOM order
    stands in for visual order. text = aria-label, else title, else visible text (≤180)."""
    p = _Projector()
    p.feed(html)
    p.close()
    lists = {k: [] for k in CAPS}
    for order, kind, rec in sorted(p.items, key=lambda x: x[0]):
        if len(lists[kind]) < CAPS[kind]:
            lists[kind].append(rec)
    dom = {"title": _ws(p.title), "url": url, "viewport": {}, "document": {}, "focus": None, "selection": "",
           "landmarks": lists["landmarks"], "controls": lists["controls"], "headings": lists["headings"],
           "slots": lists["slots"], "probe": None}
    meta = {"ids": p.ids, "order": {id(rec): order for order, _k, rec in p.items}}
    return dom, meta


def fetch_html(url, timeout=15):
    if not re.match(r"^https?://", url or "", re.I):
        raise ValueError("url must be http(s)")
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(MAX_FETCH + 1)
        if len(raw) > MAX_FETCH:
            raise ValueError("page larger than 2 MB; pass a viewport_dom digest instead")
        cs = r.headers.get_content_charset() or "utf-8"
        return raw.decode(cs, "replace"), r.geturl()


def unwrap_digest(obj):
    """Accept the raw dom dict, the viewport_dom script output {dom, digest}, or an ae result {result:{dom}}."""
    if isinstance(obj, str):
        obj = json.loads(obj)
    if not isinstance(obj, dict):
        raise ValueError("digest must be a JSON object")
    claimed = None
    for _ in range(3):
        if "dom" in obj and isinstance(obj["dom"], dict):
            claimed = obj.get("digest") or claimed
            obj = obj["dom"]
            break
        if "result" in obj and isinstance(obj["result"], dict):
            obj = obj["result"]
            continue
        break
    if not any(k in obj for k in CAPS):
        raise ValueError("no landmarks/controls/headings/slots in digest")
    dom = dict(obj)
    for k, n in CAPS.items():
        dom[k] = list(dom.get(k) or [])[:n]
    return dom, claimed


# ---------------------------------------------------------------- selectors and tour

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


def _attr(v):
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


def selector_for(rec, ids=None, hrefs=None, slots=None):
    """A stable CSS selector, or None. Only id / data-slot / a[href] — never positional guesses."""
    i = rec.get("id") or ""
    if i and (ids is None or ids.get(i, 1) == 1):
        return "#" + i if _IDENT.match(i) else "[id=" + _attr(i) + "]"
    s = rec.get("slot") or ""
    if s and (slots is None or slots.get(s, 0) == 1):
        return "[data-slot=" + _attr(s) + "]"
    h = rec.get("href") or ""
    if rec.get("tag") == "a" and h and (hrefs is None or hrefs.get(h, 0) == 1):
        return "a[href=" + _attr(h) + "]"
    return None


def _fold(s):
    s = unicodedata.normalize("NFKD", (s or "").lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def _tokens(s):
    return {t for t in re.findall(r"[a-z0-9]+", _fold(s)) if len(t) >= 3}


def _letters(s):
    return len(re.findall(r"[^\W\d_]", s or ""))


def _clip(s, n=MAX_TEXT):
    s = _ws(s)
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def build_steps(dom, goal="", meta=None, max_steps=MAX_STEPS):
    """Deterministic tour: intro say → walkTo (point + say on arrival) each primary element in DOM order → nod."""
    meta = meta or {}
    ids, dom_order = meta.get("ids"), meta.get("order") or {}
    hrefs, slots, seen = {}, {}, set()
    for k in ("controls", "landmarks", "headings", "slots"):
        for r in dom.get(k) or []:
            if r.get("href"):
                hrefs[r["href"]] = hrefs.get(r["href"], 0) + (1 if k == "controls" else 0)
            if r.get("slot") and k == "slots":
                slots[r["slot"]] = slots.get(r["slot"], 0) + 1
    # DOM order: static digests carry parse order (meta); CDP digests carry rect (document y, x).
    pool = []
    vp = dom.get("viewport") or {}
    sy, sx = vp.get("scrollY", 0) or 0, vp.get("scrollX", 0) or 0
    for kind in ("headings", "controls", "slots"):
        for idx, r in enumerate(dom.get(kind) or []):
            if r.get("visible") is False:
                continue
            if kind == "headings" and r.get("tag") not in ("h1", "h2", "h3"):
                continue
            sel = selector_for(r, ids, hrefs, slots)
            text = _ws(r.get("text"))
            if not sel or sel in seen or _letters(text) < 3:
                continue
            seen.add(sel)
            rect = r.get("rect")
            if id(r) in dom_order:
                key = (dom_order[id(r)], 0)
            elif isinstance(rect, dict) and "y" in rect:
                key = (rect["y"] + sy, rect["x"] + sx)
            else:
                key = None
            pool.append({"sel": sel, "text": text, "kind": kind, "key": key, "i": len(pool)})
    if all(c["key"] is not None for c in pool):
        pool.sort(key=lambda c: (c["key"], c["i"]))
    for n, c in enumerate(pool):
        c["order"] = n
    room = max_steps - 2  # intro + final nod
    goal_t = _tokens(goal)
    if goal_t:
        scored = [(len(goal_t & _tokens(c["text"])), c) for c in pool]
        picked = [c for s, c in sorted(scored, key=lambda x: (-x[0], x[1]["order"])) if s > 0][:room]
        if len(picked) < room:
            picked += [c for c in pool if c["kind"] == "headings" and c not in picked][: room - len(picked)]
    else:
        heads = [c for c in pool if c["kind"] == "headings"][: max(1, room // 2)]
        rest = [c for c in pool if c not in heads][: room - len(heads)]
        picked = heads + rest
    picked = sorted(picked, key=lambda c: c["order"])[:room]

    title = _clip(dom.get("title") or "esta página", 80)
    n = len(picked)
    g = _clip(goal, 120) if goal else ""
    intro = {
        "es": f"Hola, soy Asimov. Propongo {n} paradas en «{title}»" + (f" para: {g}" if g else "") + ". Tú decides cada toque.",
        "en": f"Hi, I'm Asimov. I propose {n} stops on “{title}”" + (f" for: {g}" if g else "") + ". You decide every tap.",
        "pt": f"Olá, sou o Asimov. Proponho {n} paradas em «{title}»" + (f" para: {g}" if g else "") + ". Você decide cada toque.",
    }
    steps = [{"verb": "say", "text": {k: _clip(v) for k, v in intro.items()}}]
    for c in picked:
        lab = _clip(c["text"], 140).rstrip(".")
        steps.append({"verb": "walkTo", "target": c["sel"],
                      "text": {"es": f"Aquí: «{lab}».", "en": f"Here: “{lab}”.", "pt": f"Aqui: «{lab}»."}})
    steps.append({"verb": "nod"})
    return steps


# ---------------------------------------------------------------- validation, sealing

def validate(plan, check_hash=True):
    """Same rules the page applies before it shows the approval sheet. Returns a list of problems."""
    errs = []
    if not isinstance(plan, dict):
        return ["plan must be an object"]
    if plan.get("schema") != SCHEMA:
        errs.append(f"schema must be {SCHEMA}")
    page = plan.get("page")
    if not isinstance(page, dict) or not isinstance(page.get("url", ""), str) or not isinstance(page.get("title", ""), str):
        errs.append("page must be {url, title}")
    if not re.fullmatch(r"[0-9a-f]{64}", str(plan.get("dom_digest_sha256", ""))):
        errs.append("dom_digest_sha256 must be 64 hex")
    if not isinstance(plan.get("created"), str):
        errs.append("created must be an ISO string")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not (1 <= len(steps) <= MAX_STEPS_ACCEPT):
        errs.append(f"steps must be a list of 1..{MAX_STEPS_ACCEPT}")
        steps = []
    for i, s in enumerate(steps):
        if not isinstance(s, dict) or s.get("verb") not in VERBS:
            errs.append(f"step {i}: verb must be one of {VERBS}")
            continue
        extra = set(s) - {"verb", "target", "text"}
        if extra:
            errs.append(f"step {i}: unknown keys {sorted(extra)}")
        t = s.get("target")
        if s["verb"] in NEEDS_TARGET and not t:
            errs.append(f"step {i}: {s['verb']} needs a target")
        if t is not None and (not isinstance(t, str) or not t.strip() or len(t) > 200):
            errs.append(f"step {i}: target must be a CSS selector string ≤200")
        tx = s.get("text")
        if tx is not None:
            if not isinstance(tx, dict) or not tx or set(tx) - set(LANGS) or not all(isinstance(v, str) and len(v) <= MAX_TEXT for v in tx.values()):
                errs.append(f"step {i}: text must be {{es,en,pt}} strings ≤{MAX_TEXT}")
    r = plan.get("receipt")
    if not isinstance(r, dict):
        errs.append("receipt missing")
    else:
        if r.get("authority") != AUTHORITY:
            errs.append("receipt.authority must be HUMAN://ROOT")
        if r.get("state") != "AWAITING_APPROVAL":
            errs.append("receipt.state must be AWAITING_APPROVAL")
        if check_hash and not errs and r.get("sha256") != plan_sha256(plan):
            errs.append("receipt.sha256 does not match the canonical plan (edited? re-seal it)")
    return errs


def seal(plan, ledger=None, action="WALK://PLAN"):
    """Link the plan to the local chain and compute its receipt. Appends one ledger entry."""
    plan = dict(plan)
    plan["receipt"] = {"sha256": "", "prev": ledger_head(ledger or ledger_path()), "authority": AUTHORITY,
                       "state": "AWAITING_APPROVAL"}
    errs = validate(plan, check_hash=False)
    if errs:
        raise ValueError("; ".join(errs))
    plan["receipt"]["sha256"] = plan_sha256(plan)
    entry = append_receipt(action, {"plan_sha256": plan["receipt"]["sha256"], "url": plan["page"]["url"],
                                    "dom_digest_sha256": plan["dom_digest_sha256"], "steps": len(plan["steps"]),
                                    "state": "AWAITING_APPROVAL", "read_only": True}, ledger)
    return plan, entry


def make_plan(digest=None, url=None, goal="", ledger=None, html=None, created=None):
    """digest (viewport_dom output) or url (static GET) → sealed ae.walk/0.1 plan + ledger entry."""
    warnings, meta, source = [], None, "viewport_dom"
    if digest is not None:
        dom, claimed = unwrap_digest(digest)
        d = digest_sha256(dom)
        if claimed and claimed != d:
            warnings.append("digest in input differs from recomputed sha-256; using recomputed")
    elif url or html is not None:
        if html is None:
            html, final = fetch_html(url)
            url = final or url
        dom, meta = project_html(html, url or "")
        source = "static_html"
        d = digest_sha256(dom)
    else:
        raise ValueError("pass digest (viewport_dom JSON) or url")
    steps = build_steps(dom, goal, meta)
    if len(steps) <= 2:
        warnings.append("no stable targets (id, data-slot or unique a[href]) found; tour is intro only")
    plan = {"schema": SCHEMA, "page": {"url": str(dom.get("url") or url or ""), "title": _ws(dom.get("title"))},
            "dom_digest_sha256": d, "steps": steps, "created": created or now_iso()}
    if goal:
        plan["goal"] = _clip(goal, 200)
    plan, entry = seal(plan, ledger)
    return {"success": True, "plan": plan, "source": source, "warnings": warnings,
            "counts": {k: len(dom.get(k) or []) for k in CAPS},
            "ledger": {"path": str(ledger or ledger_path()), "hash": entry["hash"], "action": entry["action"]},
            "authority": AUTHORITY, "read_only": True,
            "next": "Open the page with <asimov-walker> and call ASIMOV_WALKER.play(plan). A human holds to approve."}


def reseal(plan, ledger=None):
    """After the agent's LLM edits step texts: validate and re-seal (new receipt, new ledger entry)."""
    if isinstance(plan, str):
        plan = json.loads(plan)
    plan = {k: v for k, v in plan.items() if k != "receipt"}
    plan, entry = seal(plan, ledger, action="WALK://SEAL")
    return {"success": True, "plan": plan, "ledger": {"hash": entry["hash"], "action": entry["action"]}}


def record_decision(plan, decision, ledger=None):
    """Optional: copy the page's APPROVED/REFUSED receipt into the local chain after checking its hash."""
    if isinstance(plan, str):
        plan = json.loads(plan)
    if isinstance(decision, str):
        decision = json.loads(decision)
    errs = validate(plan)
    if decision.get("plan") != (plan.get("receipt") or {}).get("sha256"):
        errs.append("decision.plan does not match plan receipt")
    if decision.get("decision") not in ("APPROVED", "REFUSED") or decision.get("authority") != AUTHORITY:
        errs.append("decision must be APPROVED|REFUSED with authority HUMAN://ROOT")
    if decision.get("sha256") != decision_sha256(decision):
        errs.append("decision.sha256 does not match")
    if errs:
        return {"success": False, "errors": errs}
    entry = append_receipt("WALK://DECISION", {"plan_sha256": decision["plan"], "decision": decision["decision"],
                                               "page_receipt": decision["sha256"], "time": decision.get("time", "")}, ledger)
    return {"success": True, "ledger": {"hash": entry["hash"], "action": entry["action"]}}
