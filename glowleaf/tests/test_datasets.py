"""Every scenario in both datasets, with its reference reading, must lead to the expected action (no network)."""
from glowleaf.eval.run_eval import run


def test_creator_and_manager_datasets_offline():
    res = run(offline=True, delay=0)
    assert len(res["creator"]) >= 20 and len(res["manager"]) >= 20
    bad = [r for k in res for r in res[k] if not (r["intent_ok"] and r["action_ok"])]
    assert not bad, bad
