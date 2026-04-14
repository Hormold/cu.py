# cu.py — a tiny CookUnity CLI

Single-file Python client for the CookUnity subscription app. No dependencies (stdlib
only). Bring your own auth — the script pulls a bearer JWT out of a HAR file you export
from your browser, or you set `CU_TOKEN` yourself.

This is **unofficial**, built by reverse-engineering the web app's network traffic. Nothing
here is endorsed by or affiliated with CookUnity. Use it on your own account only.

## Why

The CookUnity UI makes it hard to filter 450+ meals down to the 8 you actually want to
eat. The CLI turns that into a one-liner, returns JSON, and is easy to drive from an LLM
agent.

## Install

```
git clone https://github.com/Hormold/cu.py
cd cu.py
chmod +x cu.py
```

Python 3.10+. Zero pip deps.

## Auth

1. Log into https://subscription.cookunity.com in Chrome.
2. Open DevTools → Network → record while you click around the menu.
3. Right-click the network panel → **Save all as HAR with content**.
4. Save as `~/Downloads/subscription.cookunity.com.har` (or point `CU_HAR` at it).

The script finds the most recent bearer token in the HAR. The token lives ~24h; re-record
the HAR when it dies. Or skip the HAR and set `CU_TOKEN` directly.

## Usage

```
python3 cu.py guide              # agent-oriented cheat sheet
python3 cu.py days               # list upcoming delivery dates
python3 cu.py filters            # dump every legal filter value
python3 cu.py meals DATE         # list meals for that shipping date
python3 cu.py pick DATE          # rank by (rating ↓, cal ↑, price ↑) and take --n
python3 cu.py cart DATE          # current cart
python3 cu.py meal ID|INV        # full nutrition facts, ingredients, instructions
python3 cu.py chef CHEF_ID       # chef profile + their full menu
python3 cu.py collections DATE   # menu section headers for the date
python3 cu.py add DATE INV       # add meal to cart
python3 cu.py remove DATE INV    # remove meal from cart
```

Any command producing tabular output supports `--json` for structured consumption.

### Filter flags

All repeatable. They OR on the server side.

```
--protein   all_beef | grass_fed_beef | all_chicken | all_fish | all_shellfish |
            all_plant_based | protein_tofu | eggs_and_dairy | protein_pork |
            protein_lamb | meat_alternatives | grains_legumes_veggies | ...
--cuisine   italian | mexican | japanese | korean | thai | indian | chinese |
            american | mediterranean | french | "middle eastern" | caribbean | ...
--diet      vegetarian | vegan | pescatarian | keto | glp_1 | mediterranean |
            gut_friendly
--avoid     "gluten free" | "dairy free" | "soy free" | "tree nut free" |
            "peanut free" | "pork free" | "no added sugar" | spicy
--category  meal_protein_and_veggie | meal_pasta_and_risotto | meal_salad_and_bowls |
            meal_tacos_and_burritos | breakfast | snacks | treats | drinks | ...
--chef      jose_garces | cat_cora | akhtar_nawab | esther_choi | ... (see `filters`)
--sort      recommended | reviews_desc | calories_asc | fat_asc | carbs_asc | sodium_asc
```

Client-side (applied after the server filter):

```
--search "tilapia"
--max-cal 700
--min-cal 300
--min-rating 4.3
--max-price 15
--no-premium | --only-premium
--nutrition "Carb Smart" "High Protein"
```

### Examples

```bash
# Mediterranean, no gluten, ≤650 cal, rating ≥ 4.5, pick 8
python3 cu.py pick 2026-04-20 --diet mediterranean --avoid "gluten free" \
  --max-cal 650 --min-rating 4.5 --no-premium --n 8

# Every Italian meal available on that date, sorted by review count
python3 cu.py meals 2026-04-20 --cuisine italian --sort reviews_desc

# Full nutrition facts for one meal
python3 cu.py meal ii-135522340

# Add that meal to cart
python3 cu.py add 2026-04-20 ii-135522340
```

## Agent-friendly

Run `python3 cu.py guide` to print a usage guide written for an LLM. All commands accept
`--json` and return stable shapes documented in the `Meal` dataclass in `cu.py`. This
plays nicely as a tool inside Claude Code, Aider, etc.

## What it talks to

- `GET  /sdui-service/view/menu/{date}/filters-result` — the main SDUI meal list
- `GET  /sdui-service/web/view/menu/{date}/clustered-results` — home section headers
- `GET  /sdui-service/view/v1/cart/{date}` — cart for a shipping date
- `POST /subscription-back/graphql/user` — GraphQL for `upcomingDays`, `getMeal`,
  `getChef`, `addProductToCart`, `removeProductFromCart`

Field names and query shapes were extracted from the production JS bundle. If CookUnity
changes them, things will break.

## License

MIT. See `LICENSE`.
