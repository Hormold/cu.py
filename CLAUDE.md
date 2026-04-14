# CLAUDE.md

Guidance for Claude Code (and other LLM agents) working in this repo.

## What this is

`cu.py` is a single-file, stdlib-only Python client for the CookUnity subscription web
app. It's designed to be callable as a tool from an agent. Everything lives in `cu.py` —
if you're tempted to split it, don't. The whole point is that it's one file you can
`chmod +x` and drop anywhere.

## Running it as a tool

Start every session (or the agent's first turn) with:

```
python3 cu.py guide
```

That prints an agent-oriented cheat sheet explaining commands, filter taxonomy, and
heuristics. Treat it as the source of truth — it's kept up to date alongside the code.

After that:

1. `python3 cu.py days` — find an `editable` delivery date.
2. `python3 cu.py filters --date DATE` — get the legal server-side filter values.
   Do this before guessing cuisine/diet/avoid tokens; the taxonomy has surprises
   (e.g. `glp_1`, `grains_legumes_veggies`, `"middle eastern"` with a space).
3. `python3 cu.py pick DATE --json ...` — rank candidates. JSON is easier to reason
   about than the pretty table.
4. `python3 cu.py meal <inventory_id> --json` — pull full nutrition for shortlisted
   meals before recommending them.
5. `python3 cu.py add DATE <inventory_id>` — only run this when the human explicitly
   approves. Cart mutations are user-visible.

## Constraints to respect

- **Don't mutate the cart without explicit confirmation.** `add`/`remove` change the
  user's real order. Show the plan in text first, get a yes, then run.
- **Respect allergies as server filters.** If the human says "no gluten," pass
  `--avoid "gluten free"` to `pick`/`meals`. Don't rely on substring-matching the
  ingredients text — server filters are authoritative.
- **Default to `--no-premium`.** Premium meals add ~$5 each unless the human has
  opted in.
- **Cutoff is ~4 days before delivery.** Check the `cutoff` field on the cart
  response. Trying to mutate a cart past cutoff returns an error.
- **Inventory IDs rotate per shipping date.** `ii-XXXXXXXXX` from one date won't work
  on another. If you're planning multiple weeks, re-list meals per date.

## What NOT to add

- No dependencies. Stdlib only. If you need HTTP retry logic, write it inline with
  `urllib.request`.
- No multi-file restructure. This is a single file on purpose.
- No auto-refresh of the bearer token. Auth0 + Google OAuth + captcha is not scriptable
  without a real browser. The script prints a warning when the token is expired — that's
  enough. When the user hits "token expired," direct them to `cu.py auth` for the DevTools
  snippet instructions; don't try to scrape login pages.
- No cookie-based auth. The CookUnity cookies (`@CU/TrackUuid` etc.) are analytics; the
  server gates everything on the `Authorization: eyJ...` header. Don't try to read
  Chrome's cookie jar — it won't have what you need.
- No web scraping fallbacks. Everything goes through documented SDUI or GraphQL
  endpoints. If something breaks, update the query rather than scraping HTML.
- No comments explaining what well-named code already says. The `Meal` dataclass is
  self-documenting; `_parse_card` has a clear name. Only write a comment if the *why*
  isn't obvious from the code.

## Architecture sketch

```
load_token()            ← reads ~/.config/cu.py/token or CU_TOKEN env
_req() / gql()          ← thin urllib wrappers
parse_meals()           ← turns SDUI PRODUCT_CARD nodes into Meal dataclass instances
apply_filters() / pick() ← client-side filtering + ranking
get_meal / get_chef     ← GraphQL detail queries
cart_add / cart_remove  ← GraphQL mutations
cmd_*                   ← one function per subcommand, all dispatched from main()
```

The `Meal` dataclass is the stable public shape. Everything else is implementation.

## When CookUnity changes the API

SDUI responses are nested and noisy. When a field disappears:

1. Capture a fresh request in DevTools and diff the response shape.
2. Grep the production JS bundle for the new field name:
   `curl https://subscription.cookunity.com/static/js/main.*.js -o /tmp/cu.js`
   then `grep -E 'query \w+|mutation \w+' /tmp/cu.js` to find current ops.
3. GraphQL introspection is disabled in production. Errors from malformed queries
   are descriptive — use them (e.g. `"Did you mean 'meat_type'?"`).

## Things explicitly out of scope

- Payment, addresses, delivery slots, membership upgrades — all possible via GraphQL
  but not worth the blast radius for a CLI tool.
- Favorites / wishes / reviews. The mutations exist (`createMealWish`,
  `createUserReview`) — add them if a user asks, not pre-emptively.
- Automating login. Auth0 + interactive captcha. Not happening.
