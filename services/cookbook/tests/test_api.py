"""The HTTP API end to end: a throwaway SQLite database, the fixture recipes,
a sample of the price list and a fake model. No network."""
from __future__ import annotations

import asyncio
import atexit
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

# One throwaway database per test process, shared by every test module and removed at exit.
_DB_FILE = f"{tempfile.gettempdir()}/cookbook-test-{os.getpid()}.sqlite"
os.environ.setdefault("COOKBOOK_DB_URL", f"sqlite:///{_DB_FILE}")
atexit.register(lambda: os.path.exists(_DB_FILE) and os.remove(_DB_FILE))

from fastapi.testclient import TestClient  # noqa: E402 - the database URL must be set first

from app import jobs, library, llm, net, prices, shopping  # noqa: E402
from app.database import Menu, ProductChoice, SessionLocal  # noqa: E402
from app.llm import LLMError  # noqa: E402
from app.main import app  # noqa: E402
from app.pricefeed import Meta  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
MEALS = json.loads((FIXTURES / "meals.json").read_text(encoding="utf-8"))
ROWS = [(m["idMeal"], json.dumps(m), False) for m in MEALS]
API = "/api/cookbook"


class FakeModel:
    """Stands in for Ollama: answers at once (or after ``delay``), or is down."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.down = False
        self.delay = 0.0
        self.note = {"exclude": [], "counts": [], "day_wishes": [], "max_minutes_weekdays": 0,
                     "max_minutes_weekend": 0, "likes": []}
        self.calls = {"note": 0, "week": 0, "day": 0, "terms": 0}

    async def _answer(self, kind):
        self.calls[kind] += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.down:
            raise LLMError("Ollama is not reachable at http://ollama:11434")

    async def parse_note(self, note):
        await self._answer("note")
        return self.note

    async def pick_week(self, prompt, schema, days):
        await self._answer("week")
        return {key: spec["enum"][i % len(spec["enum"])] for i, (key, spec) in enumerate(schema["properties"].items())}

    async def pick_day(self, prompt, schema):
        await self._answer("day")
        return {"recipe_id": schema["properties"]["recipe_id"]["enum"][0]}

    async def suggest_terms(self, names):
        await self._answer("terms")
        return [{"nl": "", "pantry": False} for _ in names]


FAKE = FakeModel()
_stack: list = []
client: TestClient


async def _idle():
    await asyncio.Event().wait()


def setUpModule():
    global client
    for patch in (
        mock.patch.object(library, "sync_loop", _idle), mock.patch.object(shopping.feed, "run", _idle),
        mock.patch.object(llm, "parse_note", FAKE.parse_note), mock.patch.object(llm, "pick_week", FAKE.pick_week),
        mock.patch.object(llm, "pick_day", FAKE.pick_day), mock.patch.object(llm, "suggest_terms", FAKE.suggest_terms),
    ):
        patch.start()
        _stack.append(patch)
    client = TestClient(app)
    client.__enter__()
    library.install(ROWS)
    library._loaded = True
    with mock.patch.object(prices, "MIN_STORE_PRODUCTS", 100):
        shopping.feed.index = prices.PriceIndex.from_bytes((FIXTURES / "prices_sample.json").read_bytes(), ("ah", "jumbo"))
    shopping.feed.meta = Meta(sha256="sample", size=1, fetched_at=time.time(), checked_at=time.time())
    shopping.feed._settled = True


def tearDownModule():
    client.__exit__(None, None, None)
    for patch in reversed(_stack):
        patch.stop()
    shopping.feed.index = shopping.feed.meta = None
    library.install([])


def get_state() -> dict:
    r = client.get(f"{API}/state")
    assert r.status_code == 200, r.text
    return r.json()


def wait_idle(timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        state = get_state()
        menu = state["menu"]
        swapping = menu and any(m["swapping"] for m in menu["meals"])
        if not state["busy"] and not swapping and (menu is None or menu["status"] != "pending"):
            return state
        if time.monotonic() > deadline:
            raise AssertionError(f"still busy after {timeout} s: {menu and menu['stage']}")
        time.sleep(0.05)


DEFAULT_PROFILE = {"people": 4, "allergies": [], "meats": ["chicken", "beef", "pork", "lamb", "fish", "shellfish"],
                   "appliances": ["oven", "hob", "microwave"], "budget": 75, "notes": "", "weekdays": [0, 1, 2, 3, 4]}


def make_menu(n_days: int = 3, **body) -> dict:
    days = [d["date"] for d in get_state()["days"]]
    days = days[1:1 + n_days] if n_days < 7 else days
    r = client.post(f"{API}/menus", json={"days": days, "budget": 75, "notes": "", **body})
    assert r.status_code == 202, r.text
    assert r.json()["menu"]["status"] == "pending"
    return wait_idle()["menu"]


class Base(unittest.TestCase):
    def setUp(self):
        wait_idle()
        FAKE.reset()
        self.assertEqual(client.put(f"{API}/profile", json=DEFAULT_PROFILE).status_code, 200)

    def assertSentence(self, response, status: int, contains: str = ""):
        self.assertEqual(response.status_code, status, response.text)
        detail = response.json()["detail"]
        self.assertIsInstance(detail, str)          # never pydantic's list
        self.assertTrue(detail.endswith("."), detail)
        self.assertIn(contains, detail)


class StateAndProfile(Base):
    def test_health(self):
        self.assertEqual(client.get("/api/health").json(), {"status": "ok"})

    def test_state_shape(self):
        r = client.get(f"{API}/state")
        self.assertEqual(r.headers.get("content-encoding"), "gzip")
        s = r.json()
        self.assertEqual(sorted(s), ["busy", "days", "fit", "menu", "options", "profile", "sources", "today"])
        self.assertEqual([len(s["options"][k]) for k in ("allergens", "meats", "appliances")], [8, 6, 8])
        self.assertEqual(s["options"]["stores"], [{"id": "ah", "name": "Albert Heijn"}, {"id": "jumbo", "name": "Jumbo"}])
        self.assertEqual((s["options"]["people_max"], s["options"]["budget_min"], s["options"]["notes_max"]), (12, 10, 600))
        self.assertEqual(s["profile"], DEFAULT_PROFILE)
        self.assertEqual(len(s["days"]), 7)
        self.assertEqual(s["days"][0]["date"], s["today"])
        self.assertEqual([d["label"] for d in s["days"][:3]], ["Today", "Tomorrow", ""])
        self.assertEqual(sorted(s["days"][0]), ["date", "day", "label", "month", "name", "short", "weekday"])
        self.assertEqual(s["sources"]["recipes"]["status"], "ready")
        self.assertEqual(s["sources"]["recipes"]["count"], len(MEALS))
        self.assertEqual(s["sources"]["recipes"]["dinners"], s["fit"]["of"])
        self.assertEqual(s["sources"]["prices"]["status"], "ready")
        self.assertEqual([x["id"] for x in s["sources"]["prices"]["stores"]], ["ah", "jumbo"])
        self.assertFalse(s["busy"])

    def test_fit_follows_the_profile(self):
        default = get_state()["fit"]
        self.assertGreater(default["count"], 15)
        veg = client.put(f"{API}/profile", json={"meats": []}).json()
        self.assertTrue(veg["ok"])
        self.assertEqual(veg["profile"]["meats"], [])
        self.assertLess(veg["fit"]["count"], default["count"])
        self.assertGreater(veg["fit"]["count"], 0)
        self.assertEqual(veg["fit"]["of"], default["of"])
        hob = client.put(f"{API}/profile", json={"meats": DEFAULT_PROFILE["meats"], "appliances": ["hob"]}).json()
        self.assertLess(hob["fit"]["count"], default["count"])
        none = client.put(f"{API}/profile", json={"appliances": []}).json()
        self.assertLess(none["fit"]["count"], 5)
        self.assertEqual(get_state()["fit"], none["fit"])

    def test_profile_is_a_partial_update(self):
        r = client.put(f"{API}/profile", json={"people": 2, "weekdays": [6, 0, 6], "allergies": ["dairy", "gluten"]})
        profile = r.json()["profile"]
        self.assertEqual((profile["people"], profile["weekdays"], profile["allergies"]), (2, [0, 6], ["gluten", "dairy"]))
        self.assertEqual(profile["budget"], 75)

    def test_profile_mistakes_are_sentences(self):
        for body, word in (
            ({"people": 0}, "people"), ({"people": 13}, "people"), ({"people": "4"}, "people"), ({"people": True}, "people"),
            ({"people": None}, "people"), ({"allergies": ["gluten", "sunshine"]}, "Unknown allergen"),
            ({"meats": "chicken"}, "list"), ({"appliances": ["toaster"]}, "Unknown appliance"),
            ({"budget": 5}, "budget"), ({"budget": 1001}, "budget"), ({"budget": "lots"}, "budget"),
            ({"notes": "x" * 601}, "600"), ({"notes": 5}, "note"), ({"weekdays": [7]}, "Weekdays"),
            ({"weekdays": "mon"}, "Weekdays"),
        ):
            self.assertSentence(client.put(f"{API}/profile", json=body), 400, word)
        self.assertSentence(client.put(f"{API}/profile", content=b"{not json", headers={"content-type": "application/json"}), 400)
        self.assertSentence(client.put(f"{API}/profile", json=[1, 2]), 400)
        self.assertEqual(get_state()["profile"], DEFAULT_PROFILE)       # nothing was half-saved


class Recipes(Base):
    def test_best_fits(self):
        r = client.get(f"{API}/recipes", params={"limit": 5}).json()
        self.assertEqual(len(r["recipes"]), 5)
        self.assertEqual({"count": r["count"], "of": r["of"]}, get_state()["fit"])
        card = r["recipes"][0]
        self.assertEqual(sorted(card), ["also_needs", "cost", "cuisine", "difficulty", "dish", "has_image", "id",
                                        "minutes", "protein", "time_label", "title", "uses"])
        self.assertEqual(card["also_needs"], [])
        self.assertEqual(r, client.get(f"{API}/recipes", params={"limit": 5}).json())   # the same all day
        self.assertGreaterEqual(len({c["protein"] for c in r["recipes"]}), 3)
        self.assertEqual(len(client.get(f"{API}/recipes").json()["recipes"]), 8)
        self.assertSentence(client.get(f"{API}/recipes", params={"limit": 0}), 400, "limit")
        self.assertSentence(client.get(f"{API}/recipes", params={"limit": "abc"}), 400)

    def test_detail_scales_with_the_household(self):
        two = client.get(f"{API}/recipes/52982", params={"people": 2}).json()
        six = client.get(f"{API}/recipes/52982", params={"people": 6}).json()
        self.assertEqual((two["title"], two["people"], six["people"]), ("Spaghetti alla Carbonara", 2, 6))
        self.assertEqual(two["servings"], six["servings"])
        self.assertEqual([i["original"] for i in two["ingredients"]], [i["original"] for i in six["ingredients"]])
        self.assertNotEqual([i["amount"] for i in two["ingredients"]], [i["amount"] for i in six["ingredients"]])
        self.assertTrue(two["steps"])
        self.assertIn("gluten", [a["id"] for a in two["allergens"]])
        self.assertEqual(sorted(two["allergens"][0]), ["because", "id", "label", "level"])
        for key in ("country", "category", "notes", "source_url", "video_url", "servings_assumed", "uses"):
            self.assertIn(key, two)
        self.assertEqual(client.get(f"{API}/recipes/52982").json()["people"], 4)       # the profile's by default
        self.assertSentence(client.get(f"{API}/recipes/nope"), 404, "recipe")
        self.assertSentence(client.get(f"{API}/recipes/52982", params={"people": 99}), 400, "people")

    def test_photo_is_fetched_once_and_then_served_from_the_database(self):
        calls = []

        async def fake_fetch(url, **kw):
            calls.append((url, kw))
            return net.Fetched(body=b"\xff\xd8\xff" + b"0" * 100, etag="", content_type="image/jpeg", url=url)

        with mock.patch.object(net, "fetch", fake_fetch):
            first = client.get(f"{API}/recipes/52982/image", params={"size": "small"})
            again = client.get(f"{API}/recipes/52982/image", params={"size": "small"})
            full = client.get(f"{API}/recipes/52982/image")
        self.assertEqual((first.status_code, again.status_code, full.status_code), (200, 200, 200))
        self.assertEqual(first.content, again.content)
        self.assertEqual(first.headers["content-type"], "image/jpeg")
        self.assertEqual(first.headers["cache-control"], "private, max-age=604800")
        self.assertEqual(len(calls), 2)                                  # small once, full once
        self.assertTrue(calls[0][0].startswith("https://www.themealdb.com/images/media/meals/"))
        self.assertTrue(calls[0][0].endswith("/small"))
        self.assertEqual(calls[0][1]["allowed_hosts"], frozenset({"www.themealdb.com"}))
        self.assertSentence(client.get(f"{API}/recipes/nope/image"), 404, "photo")
        self.assertSentence(client.get(f"{API}/recipes/52982/image", params={"size": "huge"}), 400, "size")

    def test_a_photo_that_cannot_be_fetched_is_a_404_and_not_retried_at_once(self):
        calls = []

        async def broken(url, **kw):
            calls.append(url)
            raise net.FetchError("TheMealDB could not be reached.", retryable=True)

        async def svg(url, **kw):
            calls.append(url)
            return net.Fetched(body=b"<svg/>", etag="", content_type="image/svg+xml", url=url)

        with mock.patch.object(net, "fetch", broken):
            self.assertSentence(client.get(f"{API}/recipes/52955/image"), 404)
            self.assertSentence(client.get(f"{API}/recipes/52955/image"), 404)
        self.assertEqual(len(calls), 1)
        with mock.patch.object(net, "fetch", svg):
            self.assertSentence(client.get(f"{API}/recipes/53000/image"), 404)   # nothing a browser could run


class Menus(Base):
    def test_a_menu_end_to_end(self):
        menu = make_menu(3)
        self.assertEqual((menu["status"], menu["picked_by"], menu["error"], menu["stage"]), ("ready", "model", "", ""))
        self.assertEqual(len(menu["meals"]), 3)
        self.assertEqual([m["date"] for m in menu["meals"]], menu["days"])
        self.assertEqual(len({m["recipe"]["id"] for m in menu["meals"]}), 3)
        self.assertIsNone(menu["understood"])                            # no note, nothing to read
        self.assertEqual(FAKE.calls["note"], 0)
        self.assertEqual(FAKE.calls["week"], 1)
        for meal in menu["meals"]:
            self.assertRegex(meal["reason"], r" · \d+ min")
            self.assertFalse(meal["swapping"])
            self.assertEqual(meal["recipe"]["also_needs"], [])
            self.assertIn(meal["name"], ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"))
        self.assertEqual(menu["meals"][0]["label"], "Tomorrow")
        shop = menu["shopping"]
        self.assertGreater(len(shop["items"]), 8)
        self.assertEqual([t["store"] for t in shop["totals"]], ["ah", "jumbo"])
        self.assertTrue(shop["prices_updated_at"].endswith("Z"))
        item = shop["items"][0]
        self.assertEqual(sorted(item), ["amount", "amount_label", "have", "id", "name", "pantry", "stores", "term",
                                        "unit", "used_in"])
        self.assertEqual(sorted(item["stores"]), ["ah", "jumbo"])
        for key in ("status", "product", "size", "price", "packs", "pay", "used", "url", "notes", "chosen", "alternatives"):
            self.assertIn(key, item["stores"]["ah"])
        self.assertTrue(all(i["have"] for i in shop["items"] if i["pantry"]))
        titles = {m["recipe"]["title"] for m in menu["meals"]}
        self.assertTrue(all(set(i["used_in"]) <= titles for i in shop["items"]))
        state = get_state()
        self.assertEqual(state["profile"]["weekdays"], sorted({__import__("datetime").date.fromisoformat(d).weekday()
                                                               for d in menu["days"]}))
        self.assertEqual(state["menu"]["id"], menu["id"])

    def test_the_note_is_read_and_enforced(self):
        FAKE.note = {**FAKE.note, "exclude": ["Salmon "], "counts": [{"what": "soup", "min": 1, "max": 1}]}
        menu = make_menu(4, notes="no salmon, one soup this week")
        self.assertEqual(FAKE.calls["note"], 1)
        self.assertEqual(menu["understood"]["exclude"], ["salmon"])
        self.assertEqual(menu["understood"]["counts"], [{"what": "soup", "min": 1, "max": 1}])
        soups = [m for m in menu["meals"] if m["recipe"]["dish"] == "soup"]
        self.assertEqual(len(soups), 1)
        self.assertTrue(soups[0]["reason"].startswith("Your one soup this week"))
        self.assertFalse(any("almon" in m["recipe"]["title"] for m in menu["meals"]))
        self.assertEqual(get_state()["profile"]["notes"], "no salmon, one soup this week")

    def test_without_the_model_rules_pick_the_menu(self):
        FAKE.down = True
        menu = make_menu(3, notes="something italian on friday")
        self.assertEqual((menu["status"], menu["picked_by"]), ("ready", "rules"))
        self.assertIsNone(menu["understood"])
        self.assertEqual(len({m["recipe"]["id"] for m in menu["meals"]}), 3)
        self.assertTrue(any(w.startswith("Your note could not be read (Ollama is not reachable") for w in menu["warnings"]))
        self.assertTrue(any("picked by simple rules" in w for w in menu["warnings"]))
        self.assertEqual(FAKE.calls, {"note": 1, "week": 0, "day": 0, "terms": 0})   # one failure is enough

    def test_only_one_job_at_a_time(self):
        FAKE.delay = 0.4
        days = [d["date"] for d in get_state()["days"]][:2]
        first = client.post(f"{API}/menus", json={"days": days, "budget": 60, "notes": ""})
        self.assertEqual(first.status_code, 202)
        self.assertEqual(first.json()["menu"]["status"], "pending")
        self.assertTrue(get_state()["busy"])
        self.assertSentence(client.post(f"{API}/menus", json={"days": days}), 409, "already")
        stages = set()
        while get_state()["busy"]:
            menu = get_state()["menu"]
            stages.add((menu["stage"], menu["stage_label"]))
            time.sleep(0.05)
        self.assertIn(("choosing", "The model is choosing dinners…"), stages)
        self.assertEqual(wait_idle()["menu"]["status"], "ready")
        self.assertEqual(get_state()["profile"]["budget"], 60)

    def test_menu_mistakes_are_sentences(self):
        days = [d["date"] for d in get_state()["days"]]
        for body, word in (
            ({}, "at least one day"), ({"days": []}, "at least one day"), ({"days": ["2020-01-01"]}, "coming seven days"),
            ({"days": [days[0], days[0]]}, "once"), ({"days": "tomorrow"}, "at least one day"),
            ({"days": days[:1], "budget": 3}, "budget"), ({"days": days[:1], "notes": "x" * 700}, "600"),
        ):
            self.assertSentence(client.post(f"{API}/menus", json=body), 400, word)
        self.assertFalse(get_state()["busy"])

    def test_no_recipe_fits(self):
        client.put(f"{API}/profile", json={"allergies": [a["id"] for a in get_state()["options"]["allergens"]],
                                           "meats": [], "appliances": []})
        self.assertEqual(get_state()["fit"]["count"], 0)
        days = [d["date"] for d in get_state()["days"]][:2]
        self.assertEqual(client.post(f"{API}/menus", json={"days": days}).status_code, 202)
        menu = wait_idle()["menu"]
        self.assertEqual(menu["status"], "failed")
        self.assertIn("No recipe fits this household", menu["error"])
        self.assertEqual((menu["meals"], menu["shopping"]), ([], None))
        self.assertEqual(client.get(f"{API}/recipes").json()["recipes"], [])

    def test_catalogue_not_ready(self):
        library.install([])
        try:
            days = [d["date"] for d in get_state()["days"]][:2]
            self.assertEqual(get_state()["sources"]["recipes"]["status"], "empty")
            self.assertSentence(client.post(f"{API}/menus", json={"days": days}), 503, "recipes")
        finally:
            library.install(ROWS)

    def test_without_prices_the_menu_still_comes(self):
        index = shopping.feed.index
        shopping.feed.index = None
        try:
            menu = make_menu(2)
        finally:
            shopping.feed.index = index
        self.assertEqual(menu["status"], "ready")
        self.assertTrue(any(w.startswith("Prices are not available right now") for w in menu["warnings"]))
        self.assertIsNone(menu["shopping"]["budget"])
        self.assertTrue(all(i["stores"]["ah"]["status"] == "none" for i in menu["shopping"]["items"]))
        self.assertTrue(all(m["recipe"]["cost"] is None for m in menu["meals"]))

    def test_interrupted_jobs_are_closed_off_at_start_up(self):
        menu = make_menu(2)
        db = SessionLocal()
        try:
            db.add(Menu(id="cut-off", status="pending", stage="choosing", days="[]"))
            db.commit()
        finally:
            db.close()
        self.assertEqual(jobs.fail_interrupted(), 1)
        state = get_state()
        self.assertEqual(state["menu"]["id"], "cut-off")
        self.assertEqual((state["menu"]["status"], state["menu"]["stage"]), ("failed", ""))
        self.assertIn("interrupted by a restart", state["menu"]["error"])
        db = SessionLocal()
        try:
            db.delete(db.get(Menu, "cut-off"))
            db.commit()
        finally:
            db.close()
        self.assertEqual(get_state()["menu"]["id"], menu["id"])


class SwapAndList(Base):
    def test_swap(self):
        menu = make_menu(3)
        day = menu["days"][1]
        before = {m["date"]: m["recipe"]["id"] for m in menu["meals"]}
        keep = next(i for i in menu["shopping"]["items"] if not i["pantry"]
                    and i["used_in"] == [menu["meals"][0]["recipe"]["title"]])
        r = client.put(f"{API}/menus/{menu['id']}/items/{keep['id']}", json={"have": True})
        self.assertTrue(r.json()["item"]["have"])
        FAKE.delay = 0.3
        r = client.post(f"{API}/menus/{menu['id']}/meals/{day}/swap")
        self.assertEqual(r.status_code, 202, r.text)
        self.assertEqual([m["swapping"] for m in r.json()["menu"]["meals"]], [False, True, False])
        self.assertEqual(r.json()["menu"]["status"], "ready")
        self.assertTrue(get_state()["busy"])
        self.assertSentence(client.post(f"{API}/menus/{menu['id']}/meals/{day}/swap"), 409)
        self.assertSentence(client.put(f"{API}/menus/{menu['id']}/items/{keep['id']}", json={"have": False}), 409)
        after = wait_idle()["menu"]
        now = {m["date"]: m["recipe"]["id"] for m in after["meals"]}
        self.assertNotEqual(now[day], before[day])
        self.assertEqual({d: i for d, i in now.items() if d != day}, {d: i for d, i in before.items() if d != day})
        self.assertNotIn(now[day], before.values())
        self.assertEqual(FAKE.calls["day"], 1)
        swapped = next(m for m in after["meals"] if m["date"] == day)
        self.assertIn("A different dinner, as you asked", swapped["reason"])
        titles = {m["recipe"]["title"] for m in after["meals"]}
        self.assertTrue(all(set(i["used_in"]) <= titles for i in after["shopping"]["items"]))
        kept = next(i for i in after["shopping"]["items"] if i["term"] == keep["term"])
        self.assertTrue(kept["have"])                                    # the tick survived the new list
        # A second swap never brings the first dinner back.
        FAKE.delay = 0
        client.post(f"{API}/menus/{menu['id']}/meals/{day}/swap")
        again = {m["date"]: m["recipe"]["id"] for m in wait_idle()["menu"]["meals"]}
        self.assertNotIn(again[day], (before[day], now[day]))

    def test_swap_mistakes(self):
        menu = make_menu(2)
        self.assertSentence(client.post(f"{API}/menus/nope/meals/{menu['days'][0]}/swap"), 404, "menu")
        self.assertSentence(client.post(f"{API}/menus/{menu['id']}/meals/2020-01-01/swap"), 404, "day")

    def test_swap_without_the_model(self):
        menu = make_menu(2)
        FAKE.down = True
        day = menu["days"][0]
        self.assertEqual(client.post(f"{API}/menus/{menu['id']}/meals/{day}/swap").status_code, 202)
        after = wait_idle()["menu"]
        self.assertNotEqual(after["meals"][0]["recipe"]["id"], menu["meals"][0]["recipe"]["id"])
        self.assertEqual(after["status"], "ready")

    def test_ticking_an_item_changes_the_totals(self):
        menu = make_menu(3)
        item = next(i for i in menu["shopping"]["items"] if not i["have"] and i["stores"]["ah"]["status"] != "none")
        before = menu["shopping"]["totals"][0]
        url = f"{API}/menus/{menu['id']}/items/{item['id']}"
        r = client.put(url, json={"have": True}).json()
        self.assertEqual((r["ok"], r["item"]["have"]), (True, True))
        self.assertAlmostEqual(r["totals"][0]["pay"], before["pay"] - item["stores"]["ah"]["pay"], places=2)
        self.assertEqual(r["totals"][0]["priced"], before["priced"] - 1)
        self.assertEqual(sorted(r), ["budget", "item", "ok", "totals"])
        back = client.put(url, json={"have": False}).json()
        self.assertEqual(back["totals"], menu["shopping"]["totals"])
        self.assertEqual(get_state()["menu"]["shopping"]["totals"], menu["shopping"]["totals"])
        self.assertSentence(client.put(url, json={"have": "yes"}), 400, "have")
        self.assertSentence(client.put(url, json={}), 400, "have")
        self.assertSentence(client.put(f"{API}/menus/{menu['id']}/items/nope", json={"have": True}), 404, "item")
        self.assertSentence(client.put(f"{API}/menus/nope/items/{item['id']}", json={"have": True}), 404, "menu")

    def test_a_chosen_product_is_used_and_remembered(self):
        # A vegetarian week: so few recipes fit that the next menu has the same dinners and the same list.
        client.put(f"{API}/profile", json={"meats": []})
        menu = make_menu(7)
        options = [i for i in menu["shopping"]["items"] if len(i["stores"]["ah"]["alternatives"]) >= 2]
        self.assertTrue(options, "the price sample offers no item with a choice")
        item = max(options, key=lambda i: (i["pantry"], len(i["used_in"])))
        auto = item["stores"]["ah"]
        other = next(a for a in auto["alternatives"] if a["product"] != auto["product"])
        url = f"{API}/menus/{menu['id']}/items/{item['id']}/product"
        r = client.put(url, json={"store": "ah", "key": other["key"]}).json()
        self.assertTrue(r["ok"])
        self.assertEqual((r["item"]["stores"]["ah"]["product"], r["item"]["stores"]["ah"]["chosen"]),
                         (other["product"], True))
        self.assertEqual(r["item"]["stores"]["jumbo"], item["stores"]["jumbo"])
        self.assertIn("totals", r)
        db = SessionLocal()
        try:
            self.assertEqual(db.get(ProductChoice, ("ah", item["term"])).key, other["key"])
        finally:
            db.close()
        self.assertSentence(client.put(url, json={"store": "aldi", "key": other["key"]}), 400, "store")
        self.assertSentence(client.put(url, json={"store": "ah", "key": "no/such-product"}), 400, "price list")
        self.assertSentence(client.put(url, json={"store": "ah"}), 400, "key")

        # A later menu prices the same term with the household's product.
        later = make_menu(7)
        same = [i for i in later["shopping"]["items"] if i["term"] == item["term"]]
        self.assertTrue(same, f"{item['term']} is not on the second list")
        self.assertEqual((same[0]["stores"]["ah"]["product"], same[0]["stores"]["ah"]["chosen"]), (other["product"], True))

        # "" goes back to the automatic pick and forgets the choice.
        url = f"{API}/menus/{later['id']}/items/{same[0]['id']}/product"
        r = client.put(url, json={"store": "ah", "key": ""}).json()
        self.assertFalse(r["item"]["stores"]["ah"]["chosen"])
        self.assertEqual(r["item"]["stores"]["ah"]["product"], auto["product"])
        db = SessionLocal()
        try:
            self.assertIsNone(db.get(ProductChoice, ("ah", item["term"])))
        finally:
            db.close()


class Guards(unittest.TestCase):
    def test_prompt_guards(self):
        self.assertTrue(llm.fits("x" * 9000, 270))
        self.assertFalse(llm.fits("x" * 12000, 270))
        self.assertFalse(llm.truncated("x" * 9000, 2600))
        self.assertTrue(llm.truncated("x" * 9500, 2050))                 # Ollama kept half the context
        self.assertFalse(llm.truncated("x" * 2700, 560))                 # a short prompt is never cut
        self.assertFalse(re.search(r"allerg|meats", llm.NOTE_PROMPT))    # the profile stays out of the note prompt


if __name__ == "__main__":
    unittest.main()
