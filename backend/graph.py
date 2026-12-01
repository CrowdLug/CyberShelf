import json

GRAPH_SQL = """
WITH RECURSIVE walk(node, ids, titles, relations, depth) AS (
    SELECT id, json_array(id), json_array(title), json_array(), 0
    FROM items WHERE id=:start AND owner_id=:owner AND deleted_at IS NULL
    UNION ALL
    SELECT dest.id, json_insert(walk.ids,'$[#]',dest.id),
           json_insert(walk.titles,'$[#]',dest.title),
           json_insert(walk.relations,'$[#]',edge.relation_type), walk.depth+1
    FROM walk
    JOIN links edge ON edge.owner_id=:owner AND edge.from_item_id=walk.node
    JOIN items dest ON dest.id=edge.to_item_id AND dest.owner_id=:owner
    WHERE walk.depth<:depth AND dest.deleted_at IS NULL
      AND (:relation IS NULL OR edge.relation_type=:relation)
      AND NOT EXISTS (SELECT 1 FROM json_each(walk.ids) AS visited WHERE visited.value=dest.id)
    LIMIT :budget
)
SELECT ids,titles,relations,depth FROM walk WHERE depth>0
ORDER BY depth,ids,relations
""".strip()

SCOPE_SQL = """
WITH RECURSIVE reachable(node,depth) AS (
    SELECT id,0 FROM items WHERE id=:start AND owner_id=:owner AND deleted_at IS NULL
    UNION
    SELECT next.id,reachable.depth+1
    FROM reachable
    JOIN links edge ON edge.owner_id=:owner AND edge.from_item_id=reachable.node
    JOIN items next ON next.id=edge.to_item_id AND next.owner_id=:owner
    WHERE reachable.depth<:depth AND next.deleted_at IS NULL AND (:public_only=0 OR next.is_public=1)
      AND (:relation IS NULL OR edge.relation_type=:relation)
)
SELECT DISTINCT node FROM reachable WHERE node<>:start
"""


def paths(db, owner, start, depth, relation=None, budget=501, *, public_only=False):
    query = dict(owner=owner, start=start, depth=depth, relation=relation, budget=budget)
    sql = GRAPH_SQL.replace("dest.deleted_at IS NULL", "dest.deleted_at IS NULL AND dest.is_public=1") if public_only else GRAPH_SQL
    return [
        {**{key: json.loads(row[key]) for key in ("ids", "titles", "relations")}, "depth": row["depth"]}
        for row in db.execute(sql, query)
    ]


def scope(db, owner, start, depth, relation=None, *, public_only=False):
    query = dict(owner=owner, start=start, depth=depth, relation=relation, public_only=public_only)
    return [row["node"] for row in db.execute(SCOPE_SQL, query)]
