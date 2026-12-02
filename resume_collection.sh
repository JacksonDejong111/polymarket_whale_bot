python collect_markets.py 2>&1 | tail -20
echo "MARKETS DONE"
python run_fills_pass1.py 2>&1 | tail -20
echo "FILLS PASS1 DONE"
python discover_by_market.py 2>&1 | tail -20
echo "MARKET DISCOVERY DONE"
