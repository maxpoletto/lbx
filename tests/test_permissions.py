from itertools import combinations

from lbx.access import Access
from lbx.db import allowed_sql
from lbx.util import canonical


def test_private_access_matches_viewer_for_every_combination(deployed):
    _, repo, snapshot = deployed
    keys = {row["label"]: row for row in snapshot["access"]}
    access = Access(snapshot["nodes"], keys)
    with repo.connect() as db:
        for size in range(len(keys) + 1):
            for names in combinations(keys, size):
                rows = db.execute(
                    f"SELECT path FROM nodes n WHERE kind='album' AND acl<>'[]' AND {allowed_sql()} ORDER BY path",
                    (canonical(names),),
                )
                assert access.unlocked(names) == [row["path"] for row in rows]


def test_repeated_requirement_retains_each_private_origin(library):
    nodes = [
        {"path": "", "parent": None, "acl": [["outer"]]},
        {"path": "trips", "parent": "", "acl": [["outer"]]},
        {"path": "trips/rigi", "parent": "trips", "acl": [["outer"], ["outer"]]},
    ]
    access = Access(nodes, library[2]["access"])
    assert [item["path"] for item in access.requirements("trips/rigi")] == ["", "trips/rigi"]
