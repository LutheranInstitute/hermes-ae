"""Offline test for ae({op:"walk_plan"}) — stdlib only, no network."""
import importlib.util, json, os, sys, tempfile, unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

DIGEST = {"success": True, "dom": {
    "title": "Demo", "url": "https://example.org/", "viewport": {"w": 800, "h": 600, "scrollX": 0, "scrollY": 0},
    "document": {"w": 800, "h": 1200}, "focus": None, "selection": "", "landmarks": [],
    "controls": [{"tag": "button", "role": "", "id": "go", "cls": "", "slot": "", "text": "Empezar curso", "href": "",
                  "rect": {"x": 10, "y": 300, "w": 90, "h": 44}, "visible": True}],
    "headings": [{"tag": "h1", "role": "", "id": "t", "cls": "", "slot": "", "text": "Bienvenida", "href": "",
                  "rect": {"x": 10, "y": 80, "w": 300, "h": 40}, "visible": True}],
    "slots": [], "probe": None}}


class TestWalkPlanOp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = {k: os.environ.get(k) for k in ("HERMES_HOME", "HERMES_AE_LEDGER", "HERMES_AE_PYTHON", "HERMES_WALKER_LEDGER")}
        os.environ["HERMES_HOME"] = self.tmp.name
        os.environ["HERMES_AE_LEDGER"] = str(Path(self.tmp.name) / "ae-receipts.jsonl")
        os.environ["HERMES_AE_PYTHON"] = sys.executable
        os.environ.pop("HERMES_WALKER_LEDGER", None)
        spec = importlib.util.spec_from_file_location("hermes_ae_wp_test", REPO_ROOT / "__init__.py")
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        tools = {}

        class Ctx:
            def register_tool(self, name, toolset, handler, schema, **kw):
                tools[name] = handler

            def __getattr__(self, n):
                return lambda *a, **k: None

        self.mod.register(Ctx())
        self.ae = tools["ae"]

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_plan_chains_into_ae_ledger(self):
        out = json.loads(self.ae({"op": "walk_plan", "digest": DIGEST, "goal": "empezar el curso"}))
        self.assertTrue(out["success"], out)
        plan = out["result"]["plan"]
        self.assertEqual(plan["schema"], "ae.walk/0.1")
        self.assertEqual([s.get("target") for s in plan["steps"] if s.get("target")], ["#t", "#go"])
        self.assertEqual(plan["receipt"]["state"], "AWAITING_APPROVAL")
        chk = json.loads(self.ae({"op": "walk_plan", "action": "check", "plan": plan}))
        self.assertTrue(chk["result"]["success"])
        v = json.loads(self.ae({"op": "verify"}))["result"]
        self.assertTrue(v["success"], v)
        actions = [json.loads(x)["action"] for x in Path(os.environ["HERMES_AE_LEDGER"]).read_text().splitlines()]
        self.assertIn("WALK://PLAN", actions)
        self.assertIn("AE://WALK_PLAN", actions)

    def test_bad_input(self):
        out = json.loads(self.ae({"op": "walk_plan"}))
        self.assertFalse(out["success"])


if __name__ == "__main__":
    unittest.main()
