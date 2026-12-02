import json

GRAPH_SQL = """
WITH RECURSIVE walk(node, node_owner, ids, titles, relations, depth) AS (
    SELECT id, owner_id, json_array(id), json_array(title), json_array(), 0
    FROM items WHERE id=:start AND owner_id=:owner AND deleted_at IS NULL
      AND (is_public=1 OR owner_id=:viewer)
    UNION ALL
    SELECT dest.id, dest.owner_id, json_insert(walk.ids,'$[#]',dest.id),
           json_insert(walk.titles,'$[#]',dest.title),
           json_insert(walk.relations,'$[#]',edge.relation_type), walk.depth+1
    FROM walk
    JOIN links edge ON edge.owner_id=walk.node_owner AND edge.from_item_id=walk.node
    JOIN items dest ON dest.id=edge.to_item_id
    WHERE walk.depth<:depth AND dest.deleted_at IS NULL AND (dest.is_public=1 OR dest.owner_id=:viewer)
      {relation_filter}
      AND NOT EXISTS (SELECT 1 FROM json_each(walk.ids) AS visited WHERE visited.value=dest.id)
    LIMIT :budget
)
SELECT ids,titles,relations,depth FROM walk WHERE depth>0
ORDER BY depth,ids,relations
""".strip()

SCOPE_SQL = """
WITH RECURSIVE reachable(node,node_owner,depth) AS (
    SELECT id,owner_id,0 FROM items WHERE id=:start AND owner_id=:owner AND deleted_at IS NULL
      AND (is_public=1 OR owner_id=:viewer)
    UNION
    SELECT next.id,next.owner_id,reachable.depth+1
    FROM reachable
    JOIN links edge ON edge.owner_id=reachable.node_owner AND edge.from_item_id=reachable.node
    JOIN items next ON next.id=edge.to_item_id
    WHERE reachable.depth<:depth AND next.deleted_at IS NULL AND (next.is_public=1 OR next.owner_id=:viewer)
      {relation_filter}
)
SELECT DISTINCT node FROM reachable WHERE node<>:start
"""


def relation_filter(relation):
    return "AND edge.relation_type=:relation" if relation is not None else ""


def path_query(relation):
    return GRAPH_SQL.format(relation_filter=relation_filter(relation))


def paths(db, owner, start, depth, relation=None, budget=501, *, viewer_id):
    query = dict(owner=owner, viewer=viewer_id, start=start, depth=depth, relation=relation, budget=budget)
    sql = path_query(relation)
    return [
        {**{key: json.loads(row[key]) for key in ("ids", "titles", "relations")}, "depth": row["depth"]}
        for row in db.execute(sql, query)
    ]


def scope(db, owner, start, depth, relation=None, *, viewer_id):
    query = dict(owner=owner, viewer=viewer_id, start=start, depth=depth, relation=relation)
    sql = SCOPE_SQL.format(relation_filter=relation_filter(relation))
    return [row["node"] for row in db.execute(sql, query)]
