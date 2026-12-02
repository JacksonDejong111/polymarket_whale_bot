"""Map a market to one of sports / politics / crypto / other.

Gamma's own `category` field is almost always empty on recent markets, so this
works off slug and question text. Slug patterns are the most reliable signal
because Polymarket's automated market families use structured slugs.

The rules below were tuned against the actual market population (2.78M markets),
not guessed. The first pass put 1.35M markets in "other", including the highest
volume markets on the platform -- Iran/Ukraine ceasefires, Fed rate decisions,
government shutdowns -- which would have made the category breakdown of profit
worse than useless, since that is exactly where the money is.

"other" is a real bucket, not a dumping ground: weather (highest/lowest
temperature) is ~97k markets and genuinely belongs there, as do equity/commodity
closes and pop-culture mention markets.

One judgment call worth knowing about when reading the category breakdown: the
Fed interest-rate markets, roughly $2.2bn of volume, are classified as "other",
not "politics". The requested taxonomy has no macro/economics bucket, and a rate
decision is not an electoral or geopolitical event. If you would rather see them
as politics, add `fed-|interest-rate` to the politics slug rule and re-run
recategorize.py -- no refetching is needed, the classifier works off stored text.
"""

import re

CRYPTO_TICKERS = (
    r"btc|eth|sol|xrp|doge|bnb|ada|avax|link|ltc|matic|pol|trx|dot|shib|hype|sui|"
    r"apt|arb|op|pepe|wif|bonk|ton|near|atom|ftm|inj|sei|tia|jup|pyth|rndr|fet|"
    r"ena|ondo|tao|kas|xlm|fil|icp|imx|stx|mnt|cro|algo|vet|grt|aave|mkr|uni|ldo"
)

SLUG_RULES = [
    # A leading ticker followed by up-or-down / updown is the automated crypto
    # family. Keep the ticker anchor: "will-x-go-up-or-down" is not a token.
    ("crypto", re.compile(
        rf"^({CRYPTO_TICKERS})[-_]"
        rf"|^({CRYPTO_TICKERS})-(up-or-down|updown)"
        rf"|-({CRYPTO_TICKERS})-(up|down)-"
        r"|updown|-updown-|\bhalving\b"
        r"|bitcoin|ethereum|solana|dogecoin|cardano|ripple|litecoin|chainlink"
        r"|crypto|altcoin|stablecoin|defi|memecoin")),
    ("sports", re.compile(
        r"^(nfl|nba|mlb|nhl|ncaa|cfb|cbb|epl|ucl|uel|laliga|seriea|bundesliga|ligue1|"
        r"mls|atp|wta|ufc|f1|pga|ppa|lpga|golf|tennis|soccer|cricket|ipl|nrl|afl|"
        r"bra\d|arg\d|mex\d|por\d|ned\d|tur\d|sco\d|bel\d|ger\d|ita\d|esp\d|fra\d|"
        r"fifwc|copa|euro|wc\d|nascar|motogp|indycar|wnba|khl|shl|liiga)[-_]"
        r"|-vs-|\bwin-on-\d{4}-\d{2}-\d{2}"
        r"|super-bowl|world-series|stanley-cup|champions-league|world-cup"
        r"|olympics|olympic|paralympic|ballon-dor|heisman|march-madness"
        r"|grand-slam|wimbledon|us-open|french-open|australian-open"
        r"|premier-league|la-liga|serie-a|formula-1|grand-prix"
        r"|boxing|wrestle|darts|snooker|cycling|tour-de-france|marathon")),
    ("politics", re.compile(
        # domestic politics
        r"election|president|senate|congress|governor|parliament|prime-minister|"
        r"attorney-general|cabinet|nominee|primary|impeach|supreme-court|"
        r"secretary-of|speaker-of|referendum|coalition|chancellor|mayor|"
        r"government-shutdown|shutdown|filibuster|confirmation-vote|"
        r"approval-rating|resign|steps-down|no-confidence|"
        # leader-exit markets: "netanyahu-out-by-march-31", "xi-jinping-out-in-2025"
        r"-out-as-|-out-by-|-out-in-|-out-before-|removed-from-office|"
        # named political figures, which carry very high volume per market
        r"trump|biden|harris|vance|netanyahu|zelensky|putin|xi-jinping|khamenei|"
        r"maduro|kim-jong|erdogan|modi|macron|starmer|milei|lula|"
        # geopolitics -- the highest-volume markets on the platform
        r"ceasefire|peace-deal|peace-talks|armistice|invade|invasion|"
        r"forces-enter|troops|airstrike|strike-on|war-with|declare-war|"
        r"supreme-leader|regime|coup|annex|sanction|nato|treaty|"
        r"hostage|nuclear-deal|nuclear-weapon|missile|"
        r"russia-x-|us-x-|israel-x-|china-x-|iran|ukraine|gaza|taiwan|"
        r"strait-of-hormuz|hormuz|red-sea|south-china-sea|"
        r"tariff|trade-deal|trade-war|immigration|deportation")),
]

# Gamma's own category, when present.
CATEGORY_MAP = {
    "us-current-affairs": "politics",
    "politics": "politics",
    "elections": "politics",
    "geopolitics": "politics",
    "world": "politics",
    "sports": "sports",
    "crypto": "crypto",
    "cryptocurrency": "crypto",
}

QUESTION_RULES = [
    ("crypto", re.compile(
        r"\b(bitcoin|ethereum|solana|crypto|btc|eth|sol|xrp|token|blockchain|"
        r"stablecoin|altcoin|memecoin)\b", re.I)),
    ("sports", re.compile(
        r"\b(win|beat|defeat|score|goal)\b.*\b(match|game|cup|league|championship|"
        r"final|tournament|season|playoff)\b", re.I)),
    ("politics", re.compile(
        r"\b(elect|president|senat|congress|governor|minister|vote|poll|ceasefire|"
        r"war|treaty|sanction|tariff)\w*\b", re.I)),
]


def classify(slug, question, raw_category):
    s = (slug or "").lower()
    for cat, rx in SLUG_RULES:
        if rx.search(s):
            return cat
    rc = (raw_category or "").strip().lower()
    if rc in CATEGORY_MAP:
        return CATEGORY_MAP[rc]
    q = question or ""
    for cat, rx in QUESTION_RULES:
        if rx.search(q):
            return cat
    return "other"
