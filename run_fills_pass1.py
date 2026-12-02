import sys
sys.path.insert(0,'.')
import config
config.PANEL_MAX_WALLETS = 3000   # pass 1: block-discovered wallets only
import collect_fills
sys.exit(collect_fills.main())
