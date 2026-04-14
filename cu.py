#!/usr/bin/env python3
"""
CookUnity subscription API helper. Single-file, stdlib only.

Auth: bearer JWT saved via `cu.py login <token>` or CU_TOKEN env. Run `cu.py auth`.
Endpoints it talks to:
  GET  /sdui-service/view/menu/{date}/filters-result?...   (meal list, SDUI)
  GET  /sdui-service/web/view/menu/{date}/clustered-results (home swimlanes)
  GET  /sdui-service/view/v1/cart/{date}                   (cart for a date)
  POST /subscription-back/graphql/user                     (upcomingDays etc.)

Commands:
  login TOKEN        save a bearer JWT to ~/.config/cu.py/token (chmod 600)
  token              print bearer + expiry
  days               upcoming delivery days
  filters            show all available server-side filter values
  meals DATE         list meals (pass --protein/--cuisine/--diet/--avoid/--chef/--category/--sort
                     to push filtering to the server; --search/--max-cal/--min-rating etc. filter
                     client-side)
  pick DATE          server+client filter, then rank by (rating ↓, cal ↑, price ↑), take --n
  cart DATE          current cart contents for a shipping date
  meal ID|INV        full meal detail (nutrition facts, chef, ingredients, recipe)
  chef CHEF_ID       chef profile + chef's meals
  collections DATE   curated collections (chef specials, merchandising rows)
  add DATE INV [--qty N]      add meal to cart
  remove DATE INV [--qty N]   remove meal from cart
  guide              print an agent-oriented usage guide (read this from a tool call)

Auth:
  Token lives in ~/.config/cu.py/token (chmod 600) after `cu.py login <jwt>`.
  Or set CU_TOKEN='eyJ...' in env. Run `cu.py auth` for the how-to.

Env:
  CU_TOKEN   override bearer token
"""

from __future__ import annotations
import argparse
import base64
import gzip
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, asdict, field
from typing import Any, Iterable

BASE = "https://subscription.cookunity.com"

AGENT_GUIDE = """\
CookUnity CLI — quick reference for an agent picking meals for a human.

Typical workflow (from cold start):

  1. `cu.py days`             → pick a DATE that shows `editable`
  2. `cu.py filters`          → discover legal values for protein/cuisine/diet/avoid/chef
  3. `cu.py pick DATE ...`    → rank candidates by rating, respecting constraints
  4. `cu.py meal INV`         → pull full nutrition + ingredients for the shortlist
  5. `cu.py add DATE INV`     → commit the choice to the cart

All table outputs have a stable column layout (space-separated, #-prefixed header). For
programmatic consumption pass `--json` to any `meals`/`pick`/`cart`/`meal`/`chef`/
`collections` call — JSON has the full shape.

Constraint cheatsheet (all filter flags accept repeats, they OR server-side):

  --protein   one of: all_beef, grass_fed_beef, all_chicken, all_fish, all_shellfish,
              all_plant_based, protein_tofu, eggs_and_dairy, protein_pork, protein_lamb,
              meat_alternatives, grains_legumes_veggies, responsibly_farmed_fish
  --cuisine   italian, mexican, japanese, korean, thai, indian, chinese, american,
              mediterranean, french, middle eastern, caribbean, african, european, asian,
              latin american, ...
  --diet      vegetarian, vegan, pescatarian, keto, glp_1, mediterranean, gut_friendly
  --avoid     "gluten free", "dairy free", "soy free", "tree nut free", "peanut free",
              "pork free", "no added sugar", spicy
  --category  meal_protein_and_veggie, meal_pasta_and_risotto, meal_salad_and_bowls,
              meal_tacos_and_burritos, breakfast, snacks, treats, drinks, protein_only, ...
  --chef      jose_garces, cat_cora, akhtar_nawab, esther_choi, ... (see `filters`)
  --sort      recommended | reviews_desc | calories_asc | fat_asc | carbs_asc | sodium_asc

Client-side filters (applied to whatever came back): --search, --min-cal, --max-cal,
--min-rating, --max-price, --no-premium, --only-premium, --nutrition "Carb Smart" "High Protein".

Meal identifiers:
  product_id      numeric, stable across batches (e.g. 13117). Use with `cu.py meal <id>`.
  inventory_id    "ii-XXXXXXXXX", changes per shipping date. Use with add/remove and also
                  works with `cu.py meal ii-...` (CLI translates).

Heuristics that tend to work well:
  - A default plan is 8 meals, $13.49–$18.48 each; premium adds ~$5. Default to
    `--no-premium` unless the human opts in.
  - Caloric goal: 400–750 cal/meal covers most diets.
  - Ratings below 4.3 are a meaningful signal to skip.
  - If the human mentions an allergy, always pass it as `--avoid "<thing> free"` instead
    of hoping the client filter catches it — server-side filters are authoritative.
  - Cutoff is 4 days before delivery (field `cutoff` on cart response). Don't try to
    mutate the cart past it.

Token lives ~24h. Refresh: grab a fresh `authorization:` header value from
DevTools and run `cu.py login <token>`. See `cu.py auth` for step-by-step.
"""


# ---------- auth ----------

def _jwt_exp(tok: str) -> int:
    payload = tok.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))["exp"]


TOKEN_FILE = os.path.expanduser("~/.config/cu.py/token")

AUTH_HELP = """\
No CookUnity token found. Get one in 30 seconds:

  1. Open https://subscription.cookunity.com in Chrome and log in.
  2. Open DevTools (F12) → Network tab.
  3. Click any request to `subscription.cookunity.com/sdui-service/...`
     or `/subscription-back/graphql/user`.
  4. In Request Headers, copy the long `authorization: eyJ...` value
     (everything after "authorization: ", no "Bearer" prefix).
  5. Either:
       export CU_TOKEN='eyJ...'
     or save it once:
       cu.py login 'eyJ...'

Tokens last ~24h. The script warns before using an expired one.
"""


def load_token() -> str:
    tok = os.environ.get("CU_TOKEN")
    if not tok and os.path.exists(TOKEN_FILE):
        tok = open(TOKEN_FILE).read().strip()
    if not tok:
        sys.exit(AUTH_HELP)
    exp = _jwt_exp(tok)
    if exp < time.time():
        print(
            f"# WARNING: token expired at {time.strftime('%F %T', time.localtime(exp))} — "
            f"run `cu.py login <new-token>`",
            file=sys.stderr,
        )
    return tok


def save_token(tok: str) -> None:
    tok = tok.strip().removeprefix("Bearer ").strip()
    if not tok.startswith("eyJ") or tok.count(".") != 2:
        sys.exit("that doesn't look like a JWT (expected 'eyJ...' with two dots)")
    _jwt_exp(tok)  # validate it parses
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    with open(TOKEN_FILE, "w") as f:
        f.write(tok)
    os.chmod(TOKEN_FILE, 0o600)
    exp = _jwt_exp(tok)
    print(f"saved to {TOKEN_FILE}  (expires {time.strftime('%F %T', time.localtime(exp))})")


# ---------- http ----------

def _req(
    method: str,
    url: str,
    token: str,
    body: dict | None = None,
    extra_headers: dict | None = None,
) -> Any:
    headers = {
        "authorization": token,
        "accept": "*/*",
        "content-type": "application/json",
        "accept-version": "1.25.0",
        "platform": "web",
        "accept-encoding": "gzip",
        "user-agent": "cu.py/1.0",
    }
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        if r.headers.get("content-encoding") == "gzip":
            raw = gzip.decompress(raw)
        text = raw.decode("utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def gql(token: str, op: str, query: str, variables: dict | None = None) -> Any:
    body = {"operationName": op, "variables": variables or {}, "query": query}
    return _req("POST", f"{BASE}/subscription-back/graphql/user", token, body)


# ---------- SDUI meal parsing ----------

@dataclass
class Meal:
    product_id: str
    inventory_id: str
    name: str
    description: str
    sku: str
    price: float
    calories: int | None
    rating: float | None
    chef: str
    premium: bool
    in_stock: bool
    image: str
    tags: list[str] = field(default_factory=list)        # "Premium", "New", "Spicy"
    nutrition_tags: list[str] = field(default_factory=list)  # "Carb Smart" etc
    restrictions: list[str] = field(default_factory=list)    # tooltip from foodTags
    detail_path: str = ""                                # /products/ii-XXX

    def one_line(self) -> str:
        cal = f"{self.calories}cal" if self.calories is not None else "   ?  "
        r = f"★{self.rating}" if self.rating is not None else "    "
        prem = "P" if self.premium else " "
        tags = ",".join(self.nutrition_tags[:2])
        return (
            f"{self.inventory_id:<16} ${self.price:>5.2f} {cal:>7} {r:>4} {prem} "
            f"{self.name[:42]:<42} | {self.chef[:18]:<18} | {tags}"
        )


def _walk(obj: Any, pred) -> Iterable[Any]:
    if pred(obj):
        yield obj
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _walk(v, pred)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v, pred)


def _text(lbl: Any) -> str:
    """Pull the inner string out of a LABEL / TEXT SDUI node."""
    if not isinstance(lbl, dict):
        return ""
    a = lbl.get("attributes", {})
    if "value" in a:
        return a["value"]
    if "text" in a:
        return _text(a["text"])
    return ""


def _parse_card(card: dict) -> Meal | None:
    attrs = card.get("attributes", {})
    extras = {}
    for act in attrs.get("actions", {}).get("onView", []):
        if act.get("type") == "TRACK":
            extras = act.get("data", {}).get("extras", {}) or {}
            break
    if not extras:
        return None

    # nutrition[] gives calories ("830 cal") and tags ("Carb Smart")
    calories = None
    nutrition_tags: list[str] = []
    for n in attrs.get("nutrition", []) or []:
        v = _text(n)
        if not v:
            continue
        if v.lower().endswith("cal"):
            try:
                calories = int(v.split()[0])
            except ValueError:
                pass
        else:
            nutrition_tags.append(v)

    # stars
    rating = None
    stars_val = _text(attrs.get("stars"))
    if stars_val:
        try:
            rating = float(stars_val)
        except ValueError:
            pass

    # chef from first chef button tooltip isn't present — fall back to sku/image
    chef = ""
    # best bet: from product_sku "LA-NAWAB-..." -> "NAWAB", or just leave blank
    # real chef name is in the detail endpoint; skip for now
    sku = extras.get("product_sku", "")
    if sku.startswith("LA-") or sku.startswith("NJ-"):
        parts = sku.split("-")
        if len(parts) > 2:
            chef = parts[1].title()

    # tags
    tags: list[str] = []
    for t in attrs.get("highlightTags", []) or []:
        v = _text(t)
        if v:
            tags.append(v)

    # restrictions
    restrictions: list[str] = []
    for f in attrs.get("foodTags", []) or []:
        tip = (f.get("attributes", {}) or {}).get("tooltip")
        if tip:
            restrictions.append(tip)

    detail_path = ""
    for act in attrs.get("actions", {}).get("onClick", []):
        if act.get("type") == "NAVIGATION":
            detail_path = act.get("data", {}).get("path", "")
            break

    try:
        price = float(extras.get("product_final_price", "0"))
    except ValueError:
        price = 0.0

    return Meal(
        product_id=extras.get("product_id", ""),
        inventory_id=extras.get("inventory_id", ""),
        name=extras.get("product_name", _text(attrs.get("title"))),
        description=_text(attrs.get("description")),
        sku=sku,
        price=price,
        calories=calories,
        rating=rating,
        chef=chef,
        premium=extras.get("product_is_premium") == "true",
        in_stock=extras.get("product_is_in_stock") == "true",
        image=extras.get("image_url", ""),
        tags=tags,
        nutrition_tags=nutrition_tags,
        restrictions=restrictions,
        detail_path=detail_path,
    )


def parse_meals(sdui: Any) -> list[Meal]:
    cards = list(_walk(sdui, lambda o: isinstance(o, dict) and o.get("type") == "PRODUCT_CARD"))
    out = []
    seen = set()
    for c in cards:
        m = _parse_card(c)
        if not m or m.inventory_id in seen:
            continue
        seen.add(m.inventory_id)
        out.append(m)
    return out


# ---------- high level ----------

def list_meals(token: str, date: str, filters: dict[str, str] | None = None) -> list[Meal]:
    qs = urllib.parse.urlencode(filters or {})
    url = f"{BASE}/sdui-service/view/menu/{date}/filters-result"
    if qs:
        url += "?" + qs
    sdui = _req("GET", url, token)
    return parse_meals(sdui)


def get_cart(token: str, date: str) -> dict:
    return _req("GET", f"{BASE}/sdui-service/view/v1/cart/{date}", token)


def upcoming_days(token: str) -> list[dict]:
    q = "query upcomingDays { upcomingDays { date available canEdit skip isPaused __typename } }"
    r = gql(token, "upcomingDays", q)
    return r["data"]["upcomingDays"]


# ---------- GraphQL: meal / chef / collections / cart ----------

_GET_MEAL = """
query getMeal($id: Int!) {
  meal(id: $id) {
    id name sku calories stars
    image { full_path }
    meal_story allergenic_statement new_meal
    short_description ingredients_statement meat_type category
    chef_id chef_firstname chef_lastname
    nutritionInfo { calories servingSize fat saturatedFat carbs fiber sugar protein sodium }
    cookingSteps { microwave_steps oven_steps }
    price premiumFee premium_special isPremium
    reviews { rating title detail nickname created_at }
  }
}
"""

_GET_CHEF = """
query getChef($id: Int!) {
  chef(id: $id) {
    id first_name last_name firstname lastname complocality compdesi stars reviews
    is_celebrity_chef instagram_user image_url logopic_url bannerpic
    countries { key label }
    companies { id name description }
    meals { entity_id name short_description calories stars reviews is_premium chef_firstname chef_lastname }
  }
}
"""

_GET_COLLECTIONS = """
query getCollections($date: String!) {
  collections(date: $date) {
    id title description authorName coverPhoto position color hideInSubscriptionHome
  }
}
"""

_ADD = """
mutation addProductToCart($date: String!, $quantity: Int!, $inventory_id: String) {
  addMeal(date: $date, quantity: $quantity, inventory_id: $inventory_id) { qty: quantity inventoryId }
}
"""

_REMOVE = """
mutation removeProductFromCart($date: String!, $quantity: Int!, $inventory_id: String) {
  deleteMeal(date: $date, quantity: $quantity, inventory_id: $inventory_id) { qty: quantity inventoryId }
}
"""


def _resolve_product_id(token: str, ref: str) -> int:
    """Accept either numeric product_id or inventory_id and return numeric id."""
    if ref.isdigit():
        return int(ref)
    if not ref.startswith("ii-"):
        raise SystemExit(f"expected numeric id or ii-... inventory id, got {ref!r}")
    # We need the numeric id — easiest path: scrape the current menu for that inventory_id
    # across a few upcoming dates until we find it.
    for d in upcoming_days(token):
        if not d.get("available"):
            continue
        for m in list_meals(token, d["date"]):
            if m.inventory_id == ref:
                return int(m.product_id)
    raise SystemExit(f"inventory id {ref} not found on any upcoming available day")


def get_meal(token: str, ref: str) -> dict:
    pid = _resolve_product_id(token, ref)
    return gql(token, "getMeal", _GET_MEAL, {"id": pid})["data"]["meal"]


def get_chef(token: str, chef_id: int) -> dict:
    return gql(token, "getChef", _GET_CHEF, {"id": int(chef_id)})["data"]["chef"]


def get_collections(token: str, date: str) -> list[dict]:
    """Top-level category clusters the menu is organized into on the home screen."""
    sdui = _req("GET", f"{BASE}/sdui-service/web/view/menu/{date}/clustered-results", token)
    out: list[dict] = []
    for h in _walk(sdui, lambda x: isinstance(x, dict)
                   and x.get("type") == "FULL_MENU_SECTION_HEADER"):
        a = h.get("attributes", {}) or {}
        title = _text(a.get("title"))
        subtitle = _text(a.get("subtitle"))
        count = ""
        # count often embedded as " · 12 meals" in subtitle
        if title:
            out.append({"title": title, "subtitle": subtitle})
    return out


def cart_add(token: str, date: str, inventory_id: str, qty: int = 1) -> dict:
    return gql(token, "addProductToCart", _ADD,
               {"date": date, "quantity": qty, "inventory_id": inventory_id})


def cart_remove(token: str, date: str, inventory_id: str, qty: int = 1) -> dict:
    return gql(token, "removeProductFromCart", _REMOVE,
               {"date": date, "quantity": qty, "inventory_id": inventory_id})


# ---------- filter taxonomy discovery ----------

def discover_filters(token: str, date: str) -> dict[str, list[tuple[str, str]]]:
    """Scrape the advancedFilters payload to list every legal filter value."""
    sdui = _req("GET", f"{BASE}/sdui-service/view/menu/{date}/filters-result", token)
    from collections import defaultdict
    out: dict[str, list[tuple[str, str]]] = defaultdict(list)

    def walk(o):
        if isinstance(o, dict):
            if o.get("type") == "ADVANCED_FILTER_CHECKBOX":
                md = o.get("metadata", {})
                title = (
                    o.get("attributes", {})
                    .get("checkbox", {}).get("attributes", {})
                    .get("title", {}).get("attributes", {})
                    .get("value", "")
                )
                if md.get("filter") and md.get("value"):
                    out[md["filter"]].append((md["value"], title))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(sdui.get("advancedFilters") or [])
    return dict(out)


# ---------- filter / pick ----------

def apply_filters(
    meals: list[Meal],
    *,
    search: str | None = None,
    max_cal: int | None = None,
    min_cal: int | None = None,
    min_rating: float | None = None,
    max_price: float | None = None,
    no_premium: bool = False,
    only_premium: bool = False,
    protein_in_sku: str | None = None,
    nutrition: list[str] | None = None,
) -> list[Meal]:
    out = []
    for m in meals:
        if search and search.lower() not in (m.name + " " + m.description).lower():
            continue
        if max_cal is not None and (m.calories or 10_000) > max_cal:
            continue
        if min_cal is not None and (m.calories or 0) < min_cal:
            continue
        if min_rating is not None and (m.rating or 0) < min_rating:
            continue
        if max_price is not None and m.price > max_price:
            continue
        if no_premium and m.premium:
            continue
        if only_premium and not m.premium:
            continue
        if protein_in_sku and protein_in_sku.lower() not in m.sku.lower():
            continue
        if nutrition:
            ntags = {t.lower() for t in m.nutrition_tags}
            if not any(n.lower() in ntags for n in nutrition):
                continue
        out.append(m)
    return out


def pick(meals: list[Meal], n: int) -> list[Meal]:
    # rank by (rating desc, calories asc, price asc) — a sane default
    def key(m: Meal):
        return (-(m.rating or 0), m.calories or 9999, m.price)
    return sorted(meals, key=key)[:n]


# ---------- cli ----------

def _print_meals(meals: list[Meal], as_json: bool) -> None:
    if as_json:
        print(json.dumps([asdict(m) for m in meals], indent=2))
        return
    print(f"# {len(meals)} meals  (P=premium)")
    print(
        f"{'inventory_id':<16} {'price':>6} {'cal':>7} {'★':>4} P "
        f"{'name':<42} | {'chef':<18} | tags"
    )
    for m in meals:
        print(m.one_line())


def cmd_token(args, token):
    exp = _jwt_exp(token)
    print(token)
    print(
        f"# expires {time.strftime('%F %T', time.localtime(exp))} "
        f"({int((exp - time.time()) / 60)} min from now)",
        file=sys.stderr,
    )


def cmd_days(args, token):
    days = upcoming_days(token)
    for d in days:
        flags = []
        if d["skip"]:
            flags.append("skip")
        if d["isPaused"]:
            flags.append("paused")
        if not d["available"]:
            flags.append("unavail")
        if d["canEdit"]:
            flags.append("editable")
        print(f"{d['date']}  {','.join(flags) or '-'}")


def _server_filters(args) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for p in getattr(args, "protein", None) or []:
        pairs.append(("proteins", p))
    for c in getattr(args, "cuisine", None) or []:
        pairs.append(("cuisines", c))
    for d in getattr(args, "diet", None) or []:
        pairs.append(("diets", d))
    for a in getattr(args, "avoid", None) or []:
        pairs.append(("avoids", a))
    for c in getattr(args, "category", None) or []:
        pairs.append(("categories", c))
    for c in getattr(args, "chef", None) or []:
        pairs.append(("chefs", c))
    if getattr(args, "sort", None):
        pairs.append(("sortBy", args.sort))
    return pairs


def cmd_meals(args, token):
    import urllib.parse as up
    pairs = _server_filters(args)
    url = f"{BASE}/sdui-service/view/menu/{args.date}/filters-result"
    if pairs:
        url += "?" + up.urlencode(pairs)
    sdui = _req("GET", url, token)
    meals = parse_meals(sdui)
    meals = apply_filters(
        meals,
        search=args.search,
        max_cal=args.max_cal,
        min_cal=args.min_cal,
        min_rating=args.min_rating,
        max_price=args.max_price,
        no_premium=args.no_premium,
        only_premium=args.only_premium,
        nutrition=args.nutrition,
    )
    _print_meals(meals, args.json)


def cmd_cart(args, token):
    c = get_cart(token, args.date)
    if args.json:
        print(json.dumps(c, indent=2))
        return
    print(f"# {c.get('titleBar')} — {c.get('title')}")
    prods = c.get("products", []) or []
    if not prods:
        print("(empty)")
    else:
        for p in prods:
            print(json.dumps(p))
    foot = c.get("footer", {})
    print(f"# footer: {foot.get('title')}  cutoff: {c.get('cutoff')}")


def cmd_pick(args, token):
    import urllib.parse as up
    pairs = _server_filters(args)
    url = f"{BASE}/sdui-service/view/menu/{args.date}/filters-result"
    if pairs:
        url += "?" + up.urlencode(pairs)
    meals = parse_meals(_req("GET", url, token))
    meals = apply_filters(
        meals,
        search=args.search,
        max_cal=args.max_cal,
        min_cal=args.min_cal,
        min_rating=args.min_rating,
        max_price=args.max_price,
        no_premium=args.no_premium,
        only_premium=args.only_premium,
        nutrition=args.nutrition,
    )
    picked = pick(meals, args.n)
    _print_meals(picked, args.json)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="CookUnity CLI")
    sp = p.add_subparsers(dest="cmd", required=True)

    sp.add_parser("token")
    sp.add_parser("days")

    def add_filter_args(x):
        x.add_argument("date")
        x.add_argument("--protein", action="append", help="repeatable; see `filters`")
        x.add_argument("--cuisine", action="append")
        x.add_argument("--diet", action="append")
        x.add_argument("--avoid", action="append")
        x.add_argument("--category", action="append")
        x.add_argument("--chef", action="append")
        x.add_argument("--sort", choices=[
            "recommended", "reviews_desc", "calories_asc",
            "fat_asc", "carbs_asc", "sodium_asc",
        ])
        x.add_argument("--search")
        x.add_argument("--max-cal", type=int)
        x.add_argument("--min-cal", type=int)
        x.add_argument("--min-rating", type=float)
        x.add_argument("--max-price", type=float)
        x.add_argument("--no-premium", action="store_true")
        x.add_argument("--only-premium", action="store_true")
        x.add_argument("--nutrition", nargs="*", help='e.g. "Carb Smart" "High Protein"')
        x.add_argument("--json", action="store_true")

    m = sp.add_parser("meals"); add_filter_args(m)
    pk = sp.add_parser("pick"); add_filter_args(pk); pk.add_argument("--n", type=int, default=8)
    c = sp.add_parser("cart"); c.add_argument("date"); c.add_argument("--json", action="store_true")

    sp.add_parser("guide")
    sp.add_parser("auth")
    lg = sp.add_parser("login"); lg.add_argument("token")
    f = sp.add_parser("filters"); f.add_argument("--date", default=None)
    md = sp.add_parser("meal"); md.add_argument("ref"); md.add_argument("--json", action="store_true")
    ch = sp.add_parser("chef"); ch.add_argument("chef_id", type=int); ch.add_argument("--json", action="store_true")
    co = sp.add_parser("collections"); co.add_argument("date"); co.add_argument("--json", action="store_true")
    ad = sp.add_parser("add"); ad.add_argument("date"); ad.add_argument("inventory_id"); ad.add_argument("--qty", type=int, default=1)
    rm = sp.add_parser("remove"); rm.add_argument("date"); rm.add_argument("inventory_id"); rm.add_argument("--qty", type=int, default=1)
    return p


def cmd_guide(args, token):
    print(AGENT_GUIDE)


def cmd_filters(args, token):
    date = args.date
    if not date:
        for d in upcoming_days(token):
            if d.get("available"):
                date = d["date"]
                break
    if not date:
        sys.exit("no available date found; pass --date YYYY-MM-DD")
    f = discover_filters(token, date)
    for group, vals in f.items():
        print(f"\n## {group}")
        for v, t in vals:
            print(f"  {v:<30} {t}")


def cmd_meal(args, token):
    m = get_meal(token, args.ref)
    if args.json:
        print(json.dumps(m, indent=2)); return
    nf = m.get("nutritionInfo") or {}
    print(f"# {m['name']}  (id={m['id']}, sku={m['sku']})")
    if m.get("short_description"):
        print(f"  {m['short_description']}")
    print(f"  chef: {m.get('chef_firstname','')} {m.get('chef_lastname','')} "
          f"(id={m.get('chef_id')})  meat_type: {m.get('meat_type')}")
    print(f"  price ${m.get('price')}  premium={m.get('isPremium')} "
          f"(+${m.get('premiumFee')})  stars={m.get('stars')}")
    print(f"  nutrition/serving ({nf.get('servingSize')}g): "
          f"{nf.get('calories')}cal  P {nf.get('protein')}g  "
          f"C {nf.get('carbs')}g  F {nf.get('fat')}g  Sod {nf.get('sodium')}mg  "
          f"Sug {nf.get('sugar')}g  Fib {nf.get('fiber')}g")
    if m.get("allergenic_statement"):
        print(f"  allergens: {m['allergenic_statement']}")
    if m.get("ingredients_statement"):
        print(f"  ingredients: {m['ingredients_statement']}")
    cs = m.get("cookingSteps") or {}
    if cs.get("microwave_steps"):
        print(f"  microwave:\n    " + cs["microwave_steps"].replace("\n", "\n    "))
    if cs.get("oven_steps"):
        print(f"  oven:\n    " + cs["oven_steps"].replace("\n", "\n    "))
    if m.get("meal_story"):
        print(f"  story: {m['meal_story'].strip()}")
    # user reviews with text
    revs = [r for r in (m.get("reviews") or []) if r.get("detail")]
    if revs:
        print(f"  recent reviews ({len(revs)}):")
        for r in revs[:5]:
            print(f"   - ★{r.get('rating') or '?'}  {r['detail'][:180]}")


def cmd_chef(args, token):
    c = get_chef(token, args.chef_id)
    if args.json:
        print(json.dumps(c, indent=2)); return
    name = f"{c.get('first_name') or c.get('firstname','')} {c.get('last_name') or c.get('lastname','')}".strip()
    print(f"# {name}  (id={c.get('id')})  {c.get('complocality','')}")
    if c.get("compdesi"):
        print(f"  {c['compdesi'][:400]}")
    print(f"  ★{c.get('stars')} ({c.get('reviews')} reviews)  celeb={c.get('is_celebrity_chef')}")
    print(f"  meals by this chef: {len(c.get('meals') or [])}")
    for m in (c.get("meals") or [])[:15]:
        print(f"   - {m.get('name'):<45} ★{m.get('stars')}  {m.get('calories')}cal  "
              f"{'P' if m.get('is_premium') else ' '}")


def cmd_collections(args, token):
    rows = get_collections(token, args.date)
    if args.json:
        print(json.dumps(rows, indent=2)); return
    for r in rows:
        print(f"  {r['title']:<30} {r.get('subtitle','')}")


def cmd_add(args, token):
    r = cart_add(token, args.date, args.inventory_id, args.qty)
    print(json.dumps(r, indent=2))


def cmd_remove(args, token):
    r = cart_remove(token, args.date, args.inventory_id, args.qty)
    print(json.dumps(r, indent=2))


def main():
    args = build_parser().parse_args()
    # commands that don't need a loaded token
    if args.cmd == "login":
        save_token(args.token); return
    if args.cmd == "auth":
        print(AUTH_HELP); return
    if args.cmd == "guide":
        print(AGENT_GUIDE); return
    token = load_token()
    {
        "token": cmd_token,
        "days": cmd_days,
        "meals": cmd_meals,
        "pick": cmd_pick,
        "cart": cmd_cart,
        "guide": cmd_guide,
        "filters": cmd_filters,
        "meal": cmd_meal,
        "chef": cmd_chef,
        "collections": cmd_collections,
        "add": cmd_add,
        "remove": cmd_remove,
    }[args.cmd](args, token)


if __name__ == "__main__":
    main()
