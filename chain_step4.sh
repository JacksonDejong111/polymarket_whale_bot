until [ "$(python -c "
import sys;sys.path.insert(0,'.')
from pmlib import db
con=db.connect()
print(con.execute(\"SELECT COUNT(*) c FROM collection_state WHERE job='decay' AND status='done'\").fetchone()['c'])
")" -ge 189 ]; do sleep 30; done
echo "=== DECAY DONE ==="
python analyze_candidates.py 2>&1 | tail -25
echo "=== CANDIDATES DONE ==="
python make_charts.py 2>&1 | tail -3
python make_report.py 2>&1 | tail -2
echo "STEP4 ALL DONE"
