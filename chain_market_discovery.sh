until [ "$(python -c "
import sys;sys.path.insert(0,'.')
from pmlib import db
con=db.connect()
r=con.execute(\"SELECT status FROM collection_state WHERE job='markets' AND key='cursor'\").fetchone()
print(r['status'] if r else 'none')
")" = "done" ]; do sleep 15; done
echo "MARKETS DONE - starting market-based discovery"
python discover_by_market.py 2>&1 | tail -30
