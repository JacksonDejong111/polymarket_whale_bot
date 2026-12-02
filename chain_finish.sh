until grep -q "MARKET DISCOVERY DONE" logs/discover_mkt.log 2>/dev/null; do sleep 20; done
echo "=== STAGE: extend panel with market-discovered wallets ==="
python run_fills_pass2.py 2>&1 | tail -12
echo "=== STAGE: build positions (so maker sampling can target gate-eligible) ==="
python build_positions.py 2>&1 | tail -8
echo "=== STAGE: sample maker share ==="
python sample_maker_pct.py 2>&1 | tail -10
echo "=== STAGE: full analysis ==="
python run_analysis.py 2>&1 | tail -70
echo "ALL DONE"
