"""Pass 2: extend the panel with market-discovered (low-turnover) wallets.

Pass 1 collected the block-discovered half. This raises the cap to the full
PANEL_MAX_WALLETS so the market-discovered half is added; pass 1's wallets are
already marked done and are skipped.
"""
import sys
sys.path.insert(0, '.')
import collect_fills
sys.exit(collect_fills.main())
